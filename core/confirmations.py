"""統一確認：需要組長決定的重大操作都經過這裡，同一件事從對話、任務頁、審核、通知進入都用同一個確認編號。

- request() 建立確認並產生待處理事項。Agent 只能建立，不能決定
- decide() 是唯一能讓操作生效的方法：核准時先檢查資料有沒有在建立後變動（例如目標被別處修改），
  變動了就標為已過期並拒絕執行，不會用舊的內容執行。每個確認只能決定一次
- 對話裡說「好」「可以」不算同意（討論不等於同意），對話引擎只會提示要按確認
- 每種動作登記檢查函式與執行函式（register），執行結果記在 result
"""
import json
import threading

import db
from core import events
from core.tx import RuleViolation, StaleWrite, transaction

ENTRIES = ("對話", "任務頁", "審核", "通知", "設定", "系統")
_HANDLERS = {}


class Expired(StaleWrite):
    """確認建立後資料已經變動，這個確認不能再用。"""


class AlreadyDecided(RuleViolation):
    """這個確認已經決定過，不會再執行一次。"""


class LeaseLost(AlreadyDecided):
    """執行權（租約）已經被對帳程序接手，原本的程序不能再寫入效果。"""


class Pending(Exception):
    """執行已經開始、還沒有全部完成（例如檔案被占用）。確認維持核准，不標成已執行，也不標成失敗。
    租約立刻釋放，對帳或重試完成後才補記為已執行。info 會寫進 result 說明目前進度。"""

    def __init__(self, info):
        super().__init__("還沒有全部完成")
        self.info = info


_ctx = threading.local()


def hold(conn, cid, owner):
    """在寫入效果的交易裡確認自己還持有租約。和對帳接手（更新租約）在資料庫層級排隊，
    所以「確認持有」與「寫入效果」之間不會被接手：要嘛效果先寫入（對帳看得到效果，只補記），要嘛接手在先（這裡失敗，不寫入）。"""
    r = conn.execute("SELECT lease_owner, executed_at FROM confirmations WHERE id=?", (cid,)).fetchone()
    if not r or r["lease_owner"] != owner or r["executed_at"]:
        raise LeaseLost("這個確認的執行權已經被對帳程序接手（原本的程序超過時間），這次不寫入，避免重複。")


def guard(conn):
    """處理函式在自己的交易裡呼叫：目前是由確認機制執行時，檢查租約。直接呼叫（沒有確認）時不做事。"""
    cur = getattr(_ctx, "lease", None)
    if cur:
        hold(conn, *cur)


class _Leased:
    def __init__(self, cid, owner):
        self.v = (cid, owner)

    def __enter__(self):
        self.prev = getattr(_ctx, "lease", None)
        _ctx.lease = self.v

    def __exit__(self, *a):
        _ctx.lease = self.prev


def _handler(action):
    if action not in _HANDLERS:  # 處理函式在各模組匯入時登記，還沒匯入就先載入
        from core import worker
        worker._load_handlers()
    return _HANDLERS[action]


def register(action, *, label, check, execute, reject=None, alternatives=(), validate_reject=None, done=None, idempotent=False,
             reject_done=None):
    """check(payload) 資料已變動時丟出 StaleWrite，規則不符丟出 RuleViolation。execute(payload, by) 回傳結果（dict）。
    reject(payload, by, extra, finalize)：拒絕時的正式處理，要能重做。可以在自己的交易裡呼叫 finalize(conn, result)，
    讓正式紀錄與完成時間一起寫入。validate_reject(payload, extra)：拒絕前的必要內容檢查（取得決定權之前）。
    reject_done(payload, row)：中斷後對帳用，拒絕的正式紀錄已經存在時回傳 True。
    done(payload, row)：中斷後對帳用，效果已經存在時回傳 True。idempotent：重做不會產生重複的結果。
    alternatives：除了核准、拒絕之外可以做的事（顯示給組長參考，不會自動執行）。"""
    _HANDLERS[action] = {"label": label, "check": check, "execute": execute, "reject": reject, "alternatives": list(alternatives),
                         "validate_reject": validate_reject, "done": done, "idempotent": idempotent, "reject_done": reject_done}


def _load():
    from core import worker
    worker._load_handlers()  # 匯入時登記各動作


def request(action, summary, payload, *, project_id, source_entry, impact=None, conversation_id=None, message_id=None,
            job_id=None, dedup_key=None, expires_at=None, replace_pending=True, emit_event=True):
    """建立確認。replace_pending：同一個專題同一種動作還沒決定的舊確認改成已過期（只保留最新的內容）。
    dedup_key 相同而且還在待確認時回傳原本那一筆。emit_event=False：這件事已經有待處理事項（例如審核完成），不重複提醒。"""
    _load()
    if action not in _HANDLERS:
        raise RuleViolation(f"不認得的確認動作：{action}")
    if source_entry not in ENTRIES:
        raise RuleViolation("確認的來源不正確。")
    with transaction() as c:
        if dedup_key:
            row = c.execute("SELECT id, status FROM confirmations WHERE dedup_key=?", (dedup_key,)).fetchone()
            if row:
                return row["id"]
        if replace_pending:
            scope = json.dumps(payload.get("scope"), ensure_ascii=False) if isinstance(payload, dict) else None
            for old in c.execute("SELECT id, payload FROM confirmations WHERE action=? AND project_id IS ? AND status='待確認'",
                                 (action, project_id)).fetchall():
                if scope is None or json.dumps(json.loads(old["payload"]).get("scope"), ensure_ascii=False) == scope:
                    c.execute("UPDATE confirmations SET status='已過期', decided_at=?, reason='有更新的確認取代', rev=rev+1"
                              " WHERE id=?", (db.now(), old["id"]))
                    _resolve_event(c, old["id"], "已忽略")
        cid = c.execute("INSERT INTO confirmations (action, summary, impact, payload, project_id, source_entry, conversation_id,"
                        " message_id, job_id, dedup_key, requested_at, expires_at, alternatives) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (action, summary, json.dumps(impact or [], ensure_ascii=False), json.dumps(payload, ensure_ascii=False),
                         project_id, source_entry, conversation_id, message_id, job_id, dedup_key, db.now(), expires_at,
                         json.dumps(_HANDLERS[action]["alternatives"], ensure_ascii=False))).lastrowid
        if emit_event:
            events.emit(f"需要你確認：{summary}", "需要確認", project_id=project_id, job_id=job_id, needs_action=True, conn=c,
                        detail=f"{_HANDLERS[action]['label']}。可以在對話、任務頁或這裡確認，結果都一樣。", dedup_key=f"confirm:{cid}")
    return cid


def _resolve_event(c, cid, status="已處理", by="組長"):
    c.execute("UPDATE agent_events SET status=?, resolved_at=?, resolved_by=? WHERE dedup_key=? AND status='待處理'",
              (status, db.now(), by, f"confirm:{cid}"))


def get(cid):
    rows = db.query("SELECT * FROM confirmations WHERE id=?", (cid,))
    if not rows:
        return None
    r = dict(rows[0])
    _load()
    r["label"] = _HANDLERS.get(r["action"], {}).get("label", r["action"])
    for k in ("payload", "impact", "result", "alternatives"):
        r[k] = json.loads(r[k]) if r[k] else None
    return r


def public(cid):
    """給畫面與 API：不含內部 payload 細節以外的東西（payload 只有編號與版本，沒有秘密）。"""
    r = get(cid)
    if not r:
        return None
    out = {k: r[k] for k in ("id", "uid", "rev", "action", "label", "summary", "impact", "alternatives", "status", "project_id",
                             "source_entry", "conversation_id", "message_id", "job_id", "requested_at", "expires_at",
                             "decided_at", "decided_by", "decided_via", "reason", "executed_at", "result")}
    out["alternatives"] = out["alternatives"] or []
    out["expired"] = r["status"] == "已過期"
    out["decidable"] = r["status"] == "待確認"
    return out


def pending(project_id=None):
    sql = "SELECT id FROM confirmations WHERE status='待確認'" + (" AND project_id=?" if project_id else "") + " ORDER BY id DESC"
    return [public(r["id"]) for r in db.query(sql, (project_id,) if project_id else ())]


def _set(cid, status, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    with transaction() as c:
        cur = c.execute(f"UPDATE confirmations SET status=?{', ' + cols if cols else ''}, rev=rev+1 WHERE id=?",
                        (status, *fields.values(), cid))
        if status in ("拒絕", "已過期", "已執行", "執行失敗"):
            _resolve_event(c, cid, "已處理" if status in ("已執行", "拒絕") else "已忽略", fields.get("decided_by") or "組長")
        return cur.rowcount


LEASE_SECONDS = 600  # 取得決定權的程序獨占執行的時間。背景對帳只接手租約已經過期的


def _later(seconds):
    from datetime import datetime, timedelta
    return (datetime.strptime(db.now(), "%Y-%m-%d %H:%M:%S") + timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


def _new_owner():
    import secrets
    return secrets.token_hex(8)


def _claim(cid, status, rev, by, via, reason, extra=None, finished=False):
    """原子地把「待確認」改成核准、拒絕或已過期：檢查與更新在同一個寫入交易，同時有多個入口按下時只有一個會成功。
    取得決定權的程序同時拿到執行租約（lease_owner），回傳租約編號。拒絕時的必要內容（extra）和決定一起寫入。
    finished=True：不需要後續處理（例如已過期、沒有拒絕處理的動作），直接記下完成時間。"""
    owner = _new_owner()
    with transaction() as c:
        sql = ("UPDATE confirmations SET status=?, decided_at=?, decided_by=?, decided_via=?, reason=?, rev=rev+1,"
               " lease_owner=?, lease_until=?, reject_extra=?, executed_at=?"
               " WHERE id=? AND status='待確認'" + (" AND rev=?" if rev is not None else ""))
        args = (status, db.now(), by, via, (reason or "").strip() or None, None if finished else owner,
                None if finished else _later(LEASE_SECONDS), json.dumps(extra, ensure_ascii=False) if extra else None,
                db.now() if finished and status == "拒絕" else None, cid) + ((int(rev),) if rev is not None else ())
        if c.execute(sql, args).rowcount == 1:
            if finished:
                _resolve_event(c, cid, "已處理" if status == "拒絕" else "已忽略", by)
            return owner
        cur = c.execute("SELECT status FROM confirmations WHERE id=?", (cid,)).fetchone()
    if cur and cur["status"] != "待確認":
        raise AlreadyDecided(f"這個確認已經是「{cur['status']}」，每個確認只能決定一次，不會再執行。")
    raise StaleWrite("這個確認在你讀取之後已經變動，請重新載入。")


def finish(cid, owner, status, result=None, conn=None):
    """持有租約的程序寫入最後結果（已執行、執行失敗、拒絕的正式處理完成、已過期），同時釋放租約。
    可以傳入呼叫端的交易，讓「效果」與「結果紀錄」一起寫入。租約已經被對帳程序接手時不會覆蓋，回傳 False。"""
    with transaction(conn=conn) as c:
        cur = c.execute("UPDATE confirmations SET status=?, executed_at=?, result=?, lease_owner=NULL, lease_until=NULL, rev=rev+1"
                        " WHERE id=? AND lease_owner=? AND executed_at IS NULL",
                        (status, None if status == "已過期" else db.now(),
                         json.dumps(result, ensure_ascii=False, default=str) if result is not None else None, cid, owner))
        if cur.rowcount != 1:
            return False
        if status in ("拒絕", "已過期", "已執行", "執行失敗"):
            by = c.execute("SELECT decided_by FROM confirmations WHERE id=?", (cid,)).fetchone()["decided_by"]
            _resolve_event(c, cid, "已處理" if status in ("已執行", "拒絕") else "已忽略", by or "組長")
        return True


def _lost(cid, r):
    """原本的程序做完了，但租約已經被對帳程序接手（執行時間超過租約）：不覆蓋對帳的結果，請組長確認。"""
    events.emit(f"「{r['summary']}」的確認執行時間超過租約，結果由對帳程序處理，請確認資料", "需要確認",
                project_id=r["project_id"], needs_action=True, dedup_key=f"confirm-lease-lost:{cid}")


def decide(cid, approve, by="組長", via="任務頁", reason=None, rev=None, extra=None):
    """組長決定。核准就執行，回傳更新後的確認。
    - 先做不改狀態的預先檢查（規則不符時確認維持待確認，可以處理後再按）。拒絕需要的內容（例如退回原因、回覆期限）也在這裡驗證
    - 再原子地取得決定權與執行租約（同時多個入口按下時只有一個會執行，其他得到 AlreadyDecided）
    - 取得後再檢查一次資料是否變動，變動就標為已過期，不用舊內容執行
    - 核准後執行，拒絕後做正式的拒絕處理（例如寫入退回紀錄）。中斷時由 recover() 依租約對帳"""
    _load()
    r = get(cid)
    if not r:
        raise RuleViolation("找不到這個確認。")
    if r["status"] != "待確認":
        raise AlreadyDecided(f"這個確認已經是「{r['status']}」，每個確認只能決定一次，不會再執行。")
    if rev is not None and int(rev) != r["rev"]:
        raise StaleWrite("這個確認在你讀取之後已經變動，請重新載入。")
    if via not in ENTRIES:
        raise RuleViolation("確認的來源不正確。")
    h = _handler(r["action"])
    if r["expires_at"] and r["expires_at"] < db.now():
        _claim(cid, "已過期", rev, by, via, "超過確認期限", finished=True)
        raise Expired("這個確認已經超過期限，請重新產生。")
    if not approve:
        if h.get("validate_reject"):
            h["validate_reject"](r["payload"], extra or {})  # 先驗證再取得決定權，驗證沒過時確認維持待確認
        owner = _claim(cid, "拒絕", rev, by, via, reason, extra=extra or None, finished=not h["reject"])
        if h["reject"]:
            _run_reject(cid, owner, r, h, by, extra or {})
        return public(cid)
    try:
        h["check"](r["payload"])  # 預先檢查：規則不符（RuleViolation）時確認維持待確認
    except StaleWrite as e:
        _claim(cid, "已過期", rev, by, via, str(e)[:300], finished=True)
        raise Expired(f"{e} 這個確認已經過期，請看過最新內容後重新確認。") from e
    owner = _claim(cid, "核准", rev, by, via, reason)
    try:
        h["check"](r["payload"])  # 取得決定權後再確認一次，避免預先檢查之後資料被改
    except (StaleWrite, RuleViolation) as e:
        finish(cid, owner, "已過期", {"error": str(e)[:300]})
        raise Expired(f"{e} 這個確認已經過期，請看過最新內容後重新確認。") from e
    return _execute(cid, r, h, by, owner)


def _run_reject(cid, owner, r, h, by, extra):
    """拒絕的正式處理。處理函式可以接收 finalize(conn, result)，在自己的交易裡同時寫入正式紀錄與完成時間（原子）。
    沒有呼叫 finalize 的處理函式，結束後才記完成時間（中斷時由對帳用同一份內容補做，處理函式必須可以重做）。"""
    state = {"done": False}

    def finalize(conn=None, result=None):
        state["done"] = True
        if not finish(cid, owner, "拒絕", result or {"rejected": True}, conn=conn):
            _lost(cid, r)
    with _Leased(cid, owner):
        h["reject"](r["payload"], by, extra, finalize)
    if not state["done"]:
        finalize()


def _execute(cid, r, h, by, owner):
    try:
        with _Leased(cid, owner):
            result = h["execute"](r["payload"], by) or {}
    except Pending as e:  # 還沒全部完成：維持核准，釋放租約讓重試或對帳接手
        with transaction() as c:
            c.execute("UPDATE confirmations SET result=?, lease_until=?, rev=rev+1 WHERE id=? AND lease_owner=? AND executed_at IS NULL",
                      (json.dumps({"pending": True, **e.info}, ensure_ascii=False, default=str), _later(-1), cid, owner))
        return public(cid)
    except Exception as e:
        if not finish(cid, owner, "執行失敗", {"error": f"{type(e).__name__}：{e}"[:300]}):
            _lost(cid, r)
        raise
    if not finish(cid, owner, "已執行", result):
        _lost(cid, r)
    return public(cid)


def _resolve_closed(cid):
    with transaction() as c:
        r = c.execute("SELECT status, decided_by FROM confirmations WHERE id=?", (cid,)).fetchone()
        _resolve_event(c, cid, "已處理" if r["status"] == "拒絕" else "已忽略", r["decided_by"] or "組長")


def _take_over(row):
    """對帳程序接手一筆租約已經過期的確認：用租約的舊值做比對交換，兩個對帳程序同時接手時只有一個成功。回傳新的租約編號或 None。"""
    owner = _new_owner()
    with transaction() as c:
        cur = c.execute("UPDATE confirmations SET lease_owner=?, lease_until=?, rev=rev+1 WHERE id=? AND status=? AND executed_at IS NULL"
                        " AND lease_owner IS ? AND lease_until IS ?",
                        (owner, _later(LEASE_SECONDS), row["id"], row["status"], row["lease_owner"], row["lease_until"]))
        return owner if cur.rowcount == 1 else None


def recover(older_than_seconds=60):
    """對帳：決定之後還沒有處理完的確認（程式在執行途中中斷）。只接手租約已經過期的（原本的程序可能還在執行），
    多個對帳程序同時執行時用租約比對交換，只有一個會接手。
    核准：
    - 動作有 done 檢查而且效果已經存在：補記為已執行，不重做（效果寫入後、結果紀錄前中斷的情況）
    - 沒有效果而且動作可以安全重做（idempotent）：重新檢查資料後執行
    - 其他：標為執行失敗並產生待處理，請組長確認後重新建立，不猜測、不重複執行
    拒絕（第 5 版起才有租約，之前的不處理）：
    - 用決定時一起存下的內容（例如退回原因）重做正式處理。處理函式要能重做（例如退回紀錄對應確認編號，不會重複）
    - 重做不成功時記下原因並產生待處理（拒絕不會變回待確認，也不會變成核准）
    回傳 [(確認編號, 結果)]。"""
    _load()
    from datetime import datetime, timedelta
    now = db.now()
    limit = (datetime.strptime(now, "%Y-%m-%d %H:%M:%S") - timedelta(seconds=older_than_seconds)).strftime("%Y-%m-%d %H:%M:%S")
    rows = db.query("SELECT id, status, lease_owner, lease_until FROM confirmations WHERE executed_at IS NULL AND ("
                    " (status='核准' AND ((lease_until IS NULL AND decided_at <= ?) OR lease_until < ?))"
                    " OR (status='拒絕' AND lease_owner IS NOT NULL AND lease_until < ?)) ORDER BY id", (limit, now, now))
    out = []
    for row in rows:
        owner = _take_over(row)
        if not owner:
            continue  # 別的對帳程序已經接手
        r = get(row["id"])
        h = _HANDLERS.get(r["action"]) or {}
        if r["status"] == "拒絕":
            out.append((r["id"], _recover_reject(r, h, owner)))
            continue
        if h.get("done") and h["done"](r["payload"], r):
            finish(r["id"], owner, "已執行", {"recovered": True})
            out.append((r["id"], "已補記"))
            continue
        if h.get("idempotent"):
            try:
                h["check"](r["payload"])
                _execute(r["id"], r, h, r["decided_by"] or "組長", owner)
                out.append((r["id"], "已重新執行" if get(r["id"])["status"] == "已執行" else "仍在處理"))
                continue
            except Exception:  # noqa: BLE001  資料已經變動或執行失敗
                st = get(r["id"])["status"]
                if st != "核准":
                    out.append((r["id"], st))
                    continue
        finish(r["id"], owner, "執行失敗", {"error": "執行途中中斷，無法確定是否完成，為了不重複執行先停止"})
        events.emit(f"「{r['summary']}」的確認執行途中中斷，需要你確認", "需要確認", project_id=r["project_id"], needs_action=True,
                    detail="請查看目前的資料，確認沒有完成後再重新建立確認。", dedup_key=f"confirm-interrupted:{r['id']}")
        out.append((r["id"], "執行失敗"))
    return out


def _recover_reject(r, h, owner):
    extra = json.loads(r["reject_extra"]) if isinstance(r.get("reject_extra"), str) else (r.get("reject_extra") or {})
    if h.get("reject_done") and h["reject_done"](r["payload"], r):
        finish(r["id"], owner, "拒絕", {"recovered": True})
        return "已補記"
    if not h.get("reject"):
        finish(r["id"], owner, "拒絕", {"recovered": True})
        return "已補記"
    try:
        state = {"done": False}

        def finalize(conn=None, result=None):
            state["done"] = True
            finish(r["id"], owner, "拒絕", {**(result or {}), "recovered": True}, conn=conn)
        with _Leased(r["id"], owner):
            h["reject"](r["payload"], r["decided_by"] or "組長", extra, finalize)
        if not state["done"]:
            finalize()
        return "已重新處理"
    except Exception as e:  # noqa: BLE001  例如回覆期限已經過了：記下原因，請組長處理
        finish(r["id"], owner, "拒絕", {"error": f"拒絕的正式處理沒有完成：{type(e).__name__}：{e}"[:300]})
        events.emit(f"「{r['summary']}」已拒絕，但正式處理沒有完成，需要你確認", "需要確認", project_id=r["project_id"],
                    needs_action=True, detail=str(e)[:300], dedup_key=f"reject-interrupted:{r['id']}")
        return "處理失敗"


def decision_extra(cid):
    """決定時一起存下的內容（拒絕的退回原因，審核畫面確認時的更正），對帳重做時使用。"""
    r = db.query("SELECT reject_extra FROM confirmations WHERE id=?", (cid,))
    return json.loads(r[0]["reject_extra"]) if r and r[0]["reject_extra"] else {}


def claim_for_job(job_id, approved, by, via="審核", extra=None):
    """審核工作從自己的畫面確認或退回時，先原子地取得同一件事的統一確認（同一件事只有一個決定）。
    另一個入口已經決定過就丟出 AlreadyDecided，這次不執行。回傳 (確認編號, 租約編號)，沒有確認時回傳 (None, None)。"""
    rows = db.query("SELECT id, status FROM confirmations WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,))
    if not rows:
        return None, None
    if rows[0]["status"] != "待確認":
        raise AlreadyDecided(f"這件審核已經從其他入口處理（{rows[0]['status']}），不會再執行。")
    owner = _claim(rows[0]["id"], "核准" if approved else "拒絕", None, by, via, None if approved else "退回修改", extra=extra)
    return rows[0]["id"], owner


def finish_for_job(cid, owner, result=None, error=None, status=None, conn=None):
    if cid is None:
        return True
    if error:
        return finish(cid, owner, status or "執行失敗", {"error": error[:300]}, conn=conn)
    return finish(cid, owner, status or "已執行", result or {}, conn=conn)
