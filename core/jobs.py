"""工作佇列：Agent 的每件工作都有狀態、步驟紀錄，可以重試，同一件事重複送出不會重做。

狀態：待執行 → 執行中 → 等待確認（需要使用者決定）→ 完成，或失敗、已取消。
允許的轉換由資料庫觸發器檢查，程式寫錯也不會跳過步驟。
"""
import json
from contextlib import contextmanager

import db
from core.tx import RuleViolation, transaction


def create(kind, title, *, project_id=None, payload=None, idempotency_key=None, parent_job_id=None, created_by="組長",
           conn=None):
    """建立工作。同一個 idempotency_key 已經有工作時，回傳原本那一件（不重複建立）。回傳 (job_id, 是否新建)。
    conn：和其他寫入放在同一個交易（例如對話訊息與回覆工作一起建立，不會只建一半）。"""
    with transaction(conn=conn) as c:
        if idempotency_key:
            row = c.execute("SELECT id FROM jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if row:
                return row[0], False
        depth = 0
        if parent_job_id:
            depth = c.execute("SELECT depth FROM jobs WHERE id=?", (parent_job_id,)).fetchone()[0] + 1
        jid = c.execute("INSERT INTO jobs (project_id, kind, title, payload, idempotency_key, parent_job_id, depth, created_by,"
                        " created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (project_id, kind, title, json.dumps(payload or {}, ensure_ascii=False), idempotency_key,
                         parent_job_id, depth, created_by, db.now())).lastrowid
        return jid, True


def get(job_id):
    rows = db.query("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not rows:
        return None
    j = rows[0]
    j["payload"] = json.loads(j["payload"] or "{}")
    j["result"] = json.loads(j["result"]) if j["result"] else None
    j["steps"] = db.query("SELECT * FROM job_steps WHERE job_id=? ORDER BY seq", (job_id,))
    return j


def set_status(job_id, status, *, result=None, error=None, conn=None):
    with transaction(conn=conn) as c:
        fields = {"status": status}
        if status == "執行中":
            fields["started_at"] = db.now()
            c.execute("UPDATE jobs SET attempts=attempts+1 WHERE id=?", (job_id,))
        if status in ("完成", "失敗", "已取消"):
            fields["finished_at"] = db.now()
        if result is not None:
            fields["result"] = json.dumps(result, ensure_ascii=False)
        if error is not None:
            fields["error"] = error
        cols = ", ".join(f"{k}=?" for k in fields)
        c.execute(f"UPDATE jobs SET {cols}, rev=rev+1 WHERE id=?", (*fields.values(), job_id))


@contextmanager
def step(job_id, name):
    """記錄一個步驟。步驟中出錯會記為失敗並往外丟，交給呼叫者決定整件工作的狀態。"""
    with transaction() as c:
        seq = (c.execute("SELECT MAX(seq) FROM job_steps WHERE job_id=?", (job_id,)).fetchone()[0] or 0) + 1
        sid = c.execute("INSERT INTO job_steps (job_id, seq, name, status, started_at) VALUES (?,?,?,?,?)",
                        (job_id, seq, name, "執行中", db.now())).lastrowid
    box = {"detail": ""}
    try:
        yield box
    except BaseException as e:
        with transaction() as c:
            c.execute("UPDATE job_steps SET status='失敗', detail=?, finished_at=? WHERE id=?",
                      (box["detail"] or f"{type(e).__name__}：{e}"[:500], db.now(), sid))
        raise
    with transaction() as c:
        c.execute("UPDATE job_steps SET status=?, detail=?, finished_at=? WHERE id=?",
                  (box.get("status", "完成"), box["detail"], db.now(), sid))


def cancel(job_id, by="組長"):
    j = get(job_id)
    if not j or j["status"] not in ("待執行", "等待確認"):
        raise RuleViolation("這件工作現在不能取消。")
    set_status(job_id, "已取消", error=f"{by}取消")
