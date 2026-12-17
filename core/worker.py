"""持久工作 worker（DEC-08）：網頁只建立工作，由 worker 從資料庫的佇列取出執行。

- 取得工作時取得租約（lease），執行期間定時心跳延長租約。程式突然中止時租約會過期
- 每個步驟完成就寫 checkpoint，重新執行時從 checkpoint 接續，已經做過的副作用（例如已存的審核）不重做
- 重新啟動時對帳：租約過期的工作，可以安全接續的放回佇列（有上限），不能判定的轉為失敗並請組長確認
- 暫時性錯誤（連線、逾時、模型服務忙碌）自動重試，次數有上限、等待時間遞增。用完次數成為「死信」，產生待處理事項
- 取消：待執行、等待確認的工作直接取消。執行中的工作設定取消請求，worker 在步驟之間停下
- 同一件事重複送出用 idempotency_key 合併（jobs.create）

不使用 FastAPI BackgroundTasks，也不在請求裡執行長時間工作。
"""
import json
import os
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta

import db
from core import events
from core.tx import RuleViolation, transaction

LEASE_SECONDS = 120
POLL_SECONDS = 2
RETRY_DELAYS = (30, 120)  # 第 1、2 次自動重試前等待的秒數

HANDLERS = {}   # kind → 函式(ctx)
RESUMABLE = set()  # 中斷後可以安全接續的工作種類（每個步驟都有 checkpoint 與副作用對帳）


class Transient(Exception):
    """暫時性錯誤：可以自動重試。"""


class Cancelled(Exception):
    """組長取消了執行中的工作，worker 在步驟之間停下。"""


class LeaseLost(Exception):
    """租約已經被收回（例如程式卡住太久、被對帳放回佇列），這個 worker 不能再寫入結果。"""


def register(kind, fn, resumable=False):
    HANDLERS[kind] = fn
    if resumable:
        RESUMABLE.add(kind)


def _ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _now():
    return datetime.strptime(db.now(), "%Y-%m-%d %H:%M:%S")


def new_worker_id():
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


def is_transient(e):
    if isinstance(e, Transient):
        return True
    name = type(e).__name__
    text = str(e)
    if name in ("TimeoutError", "ConnectionError", "ConnectTimeout", "ReadTimeout", "ServiceUnavailable"):
        return True
    return name == "LLMError" and any(k in text for k in ("逾時", "暫時", "忙碌", "503", "429", "連線"))


# ---------- 執行環境 ----------
class Context:
    """交給工作處理函式使用：讀寫 checkpoint、心跳、檢查取消。"""

    def __init__(self, job, worker_id):
        self.job = job
        self.job_id = job["id"]
        self.worker = worker_id
        self.payload = json.loads(job["payload"] or "{}")
        self.checkpoint = json.loads(job["checkpoint"] or "{}")

    def beat(self):
        """延長租約。租約被收回或有取消請求時丟出例外，讓處理函式在步驟之間停下。"""
        with transaction() as c:
            cur = c.execute("UPDATE jobs SET heartbeat_at=?, lease_until=? WHERE id=? AND worker=? AND status='執行中'",
                            (db.now(), _ts(_now() + timedelta(seconds=LEASE_SECONDS)), self.job_id, self.worker))
            if cur.rowcount != 1:
                raise LeaseLost(f"工作 {self.job_id} 的租約已經不在這個 worker")
            if c.execute("SELECT cancel_requested FROM jobs WHERE id=?", (self.job_id,)).fetchone()[0]:
                raise Cancelled("組長取消了這件工作")

    def done(self, key):
        return key in self.checkpoint

    def save(self, key, value=True):
        """記下一個步驟的結果。只有持有租約的 worker 能寫。"""
        self.checkpoint[key] = value
        with transaction() as c:
            cur = c.execute("UPDATE jobs SET checkpoint=?, heartbeat_at=? WHERE id=? AND worker=? AND status='執行中'",
                            (json.dumps(self.checkpoint, ensure_ascii=False), db.now(), self.job_id, self.worker))
            if cur.rowcount != 1:
                raise LeaseLost(f"工作 {self.job_id} 的租約已經不在這個 worker")


# ---------- 佇列操作 ----------
def claim(worker_id, kinds=None, job_id=None):
    """取一件可以執行的工作（待執行、沒有取消請求、已過等待時間），取得租約。沒有就回傳 None。
    job_id：指定要執行的那一件（立即執行時用，不檢查等待時間）。"""
    kinds = list(kinds or HANDLERS)
    if not kinds:
        return None
    with transaction() as c:
        ready = " AND NOT EXISTS (SELECT 1 FROM jobs par WHERE par.id=jobs.parent_job_id AND par.kind='對話回覆' AND par.status IN ('待執行','執行中'))"
        if job_id is not None:
            row = c.execute(f"SELECT * FROM jobs WHERE id=? AND status='待執行' AND cancel_requested=0"
                            f" AND kind IN ({','.join('?' * len(kinds))})"+ready, (job_id, *kinds)).fetchone()
        else:
            row = c.execute(f"SELECT * FROM jobs WHERE status='待執行' AND cancel_requested=0 AND kind IN ({','.join('?' * len(kinds))})"
                            +ready+" AND (run_after IS NULL OR run_after <= ?) ORDER BY id LIMIT 1", (*kinds, db.now())).fetchone()
        if not row:
            return None
        cur = c.execute("UPDATE jobs SET status='執行中', attempts=attempts+1, started_at=?, worker=?, heartbeat_at=?, lease_until=?,"
                        " run_after=NULL, rev=rev+1 WHERE id=? AND status='待執行' AND rev=?",
                        (db.now(), worker_id, db.now(), _ts(_now() + timedelta(seconds=LEASE_SECONDS)), row["id"], row["rev"]))
        if cur.rowcount != 1:
            return None  # 另一個 worker 先取走了
        return dict(c.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())


def _finish(c, job_id, worker_id, status, *, result=None, error=None):
    fields = {"status": status, "worker": None, "lease_until": None}
    if status in ("完成", "失敗", "已取消"):
        fields["finished_at"] = db.now()
    if result is not None:
        fields["result"] = json.dumps(result, ensure_ascii=False)
    if error is not None:
        fields["error"] = error[:500]
    cols = ", ".join(f"{k}=?" for k in fields)
    cur = c.execute(f"UPDATE jobs SET {cols}, rev=rev+1 WHERE id=? AND worker=? AND status='執行中'",
                    (*fields.values(), job_id, worker_id))
    return cur.rowcount == 1


def run_specific(job_id, worker_id=None):
    """立即執行指定的工作（和常駐 worker 同一條路）。"""
    _load_handlers()
    return run_one(worker_id or new_worker_id(), job_id=job_id)


def run_one(worker_id, kinds=None, job_id=None):
    """執行一件工作。回傳 (job_id, 結束狀態)，沒有工作時回傳 None。"""
    job = claim(worker_id, kinds, job_id=job_id)
    if not job:
        return None
    ctx = Context(job, worker_id)
    jid = job["id"]
    try:
        outcome = HANDLERS[job["kind"]](ctx) or {}
    except LeaseLost:
        return jid, "租約遺失"
    except Cancelled:
        with transaction() as c:
            if _finish(c, jid, worker_id, "待執行"):  # 執行中不能直接取消，先放回再取消（資料庫的狀態規則）
                c.execute("UPDATE jobs SET status='已取消', finished_at=?, error='組長取消', rev=rev+1 WHERE id=?", (db.now(), jid))
        return jid, "已取消"
    except Exception as e:
        return jid, _failed(job, worker_id, e)
    status = outcome.get("status", "完成")
    with transaction() as c:
        if not _finish(c, jid, worker_id, status, result=outcome.get("result"), error=outcome.get("error")):
            return jid, "租約遺失"
    return jid, status


def _failed(job, worker_id, e):
    jid = job["id"]
    err = f"{type(e).__name__}：{e}"
    with transaction() as c:
        cur = c.execute("SELECT attempts, max_attempts FROM jobs WHERE id=?", (jid,)).fetchone()
        if not _finish(c, jid, worker_id, "失敗", error=err):
            return "租約遺失"
        if is_transient(e) and cur["attempts"] < cur["max_attempts"]:
            delay = RETRY_DELAYS[min(cur["attempts"] - 1, len(RETRY_DELAYS) - 1)]
            c.execute("UPDATE jobs SET status='待執行', run_after=?, rev=rev+1 WHERE id=?",
                      (_ts(_now() + timedelta(seconds=delay)), jid))
            events.emit(f"工作「{job['title']}」暫時失敗，{delay} 秒後自動重試", "工作重試", project_id=job["project_id"],
                        job_id=jid, detail=err[:300], conn=c, dedup_key=f"retry:{jid}:{cur['attempts']}")
            return "自動重試"
        dead = cur["attempts"] >= cur["max_attempts"]
        events.emit(f"工作「{job['title']}」" + ("多次失敗，已停止自動重試" if dead else "失敗"), "工作失敗",
                    project_id=job["project_id"], job_id=jid, needs_action=True, conn=c, dedup_key=f"failed:{jid}:{cur['attempts']}",
                    detail=err[:300] + ("。可以在工作頁面查看步驟紀錄後決定要不要重試。" if not dead else "。這件工作已轉為待處理，不會再自動執行。"))
    return "失敗"


def request_cancel(job_id, by="組長"):
    """取消工作。待執行、等待確認的直接取消，執行中的設定取消請求，由 worker 在步驟之間停下。"""
    with transaction() as c:
        j = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not j:
            raise RuleViolation("找不到這件工作。")
        if j["status"] in ("待執行", "等待確認"):
            c.execute("UPDATE jobs SET status='已取消', cancel_requested=1, finished_at=?, error=?, rev=rev+1 WHERE id=?",
                      (db.now(), f"{by}取消", job_id))
            return "已取消"
        if j["status"] == "執行中":
            c.execute("UPDATE jobs SET cancel_requested=1, rev=rev+1 WHERE id=?", (job_id,))
            return "取消中"
        raise RuleViolation("這件工作已經結束，不能取消。")


def reconcile():
    """啟動時與定期執行：處理租約過期（worker 中斷）的工作。
    可以安全接續的放回佇列（下次從 checkpoint 接續），次數用完或不能安全接續的轉為失敗並請組長確認。"""
    out = []
    with transaction() as c:
        rows = c.execute("SELECT * FROM jobs WHERE status='執行中' AND (lease_until IS NULL OR lease_until < ?)", (db.now(),)).fetchall()
        for j in rows:
            if j["cancel_requested"]:
                c.execute("UPDATE jobs SET status='待執行', worker=NULL, lease_until=NULL, rev=rev+1 WHERE id=?", (j["id"],))
                c.execute("UPDATE jobs SET status='已取消', finished_at=?, error='組長取消（worker 中斷後處理）', rev=rev+1 WHERE id=?",
                          (db.now(), j["id"]))
                out.append((j["id"], "已取消"))
            elif j["kind"] in RESUMABLE and j["attempts"] < j["max_attempts"]:
                c.execute("UPDATE jobs SET status='待執行', worker=NULL, lease_until=NULL, rev=rev+1 WHERE id=?", (j["id"],))
                events.emit(f"工作「{j['title']}」執行中斷，已排回佇列，會從中斷的步驟接續", "工作接續", project_id=j["project_id"],
                            job_id=j["id"], conn=c, dedup_key=f"resume:{j['id']}:{j['attempts']}")
                out.append((j["id"], "放回佇列"))
            else:
                c.execute("UPDATE jobs SET status='失敗', worker=NULL, lease_until=NULL, finished_at=?, error=?, rev=rev+1 WHERE id=?",
                          (db.now(), "執行中斷，無法判定已經做到哪裡，為了不重複執行先停止", j["id"]))
                events.emit(f"工作「{j['title']}」執行中斷，需要你確認", "工作失敗", project_id=j["project_id"], job_id=j["id"],
                            needs_action=True, conn=c, dedup_key=f"interrupted:{j['id']}:{j['attempts']}",
                            detail="這件工作不能自動接續（或接續次數已用完）。請查看步驟紀錄，確認後再決定要不要重試。")
                out.append((j["id"], "轉為失敗"))
    return out


def dead_letters(project_id=None):
    sql = "SELECT * FROM jobs WHERE status='失敗' AND attempts >= max_attempts" + (" AND project_id=?" if project_id else "")
    return db.query(sql + " ORDER BY id", (project_id,) if project_id else ())


# ---------- 常駐執行 ----------
class Worker(threading.Thread):
    """在背景執行緒輪詢佇列。也可以用 python -m tools.run_worker 在獨立的程序執行。"""

    def __init__(self, poll=POLL_SECONDS):
        super().__init__(daemon=True, name="teamlead-worker")
        self.id = new_worker_id()
        self.poll = poll
        self.stop_event = threading.Event()
        self.last_reconcile = 0.0

    def run(self):
        _load_handlers()
        while not self.stop_event.is_set():
            try:
                if time.monotonic() - self.last_reconcile > LEASE_SECONDS / 2:
                    reconcile()
                    from core import chat, confirmations, notifications
                    confirmations.recover()  # 核准後執行到一半中斷的確認
                    chat.reconcile()  # 沒有回覆工作的訊息（理論上不會發生，防萬一）
                    notifications.retry_failed()  # 明確失敗的通知再試（有上限），結果不明的不重送
                    self.last_reconcile = time.monotonic()
                if run_one(self.id) is None:
                    from core import notifications
                    notifications.deliver_pending()
                    self.stop_event.wait(self.poll)
            except Exception as e:  # 佇列本身的錯誤（例如維護中、資料庫鎖住）不讓 worker 停掉，同一種錯誤只印一次
                name = type(e).__name__
                if name != getattr(self, "last_error", None):
                    print(f"[worker] 暫停：{name}（狀況解除後自動繼續）", flush=True)
                    self.last_error = name
                self.stop_event.wait(self.poll)
                continue
            self.last_error = None

    def stop(self):
        self.stop_event.set()


def _load_handlers():
    from core import (shared_word, chat, connectors, coordination, exports, integrations, moodle_intake, packages, plans, polish,  # noqa: F401
                      review_flow, revisions, projects, rule_history, rule_scope, model_budget, requirement_changes, retention, skill_registry, specialists, draft_changes)  # 匯入時登記處理函式


def drain(worker_id=None, limit=50):
    """測試與命令列用：把目前可以執行的工作都執行完。回傳 [(job_id, 狀態)]。"""
    _load_handlers()
    worker_id = worker_id or new_worker_id()
    out = []
    for _ in range(limit):
        r = run_one(worker_id)
        if r is None:
            break
        out.append(r)
    return out
