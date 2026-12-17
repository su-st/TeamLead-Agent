"""專題的評估資料來源（第 7 版）。

來源只能新增紀錄，最新一筆是目前的來源。新專題一律先是「未知」，模擬或展示模式建立時補一筆「模擬」。
「真實」只能由組長明確標示並寫原因，模擬或展示模式下不能標成真實。未知來源不會被當成真實成效。
"""
import db
from core import evaluation, schema_v7
from core.tx import RuleViolation, StaleWrite, read, transaction

TYPES = schema_v7.SOURCE_TYPES


class SourceError(RuleViolation):
    pass


class Conflict(StaleWrite):
    pass


def _row(r):
    return {"rev": r["id"], "data_type": r["data_type"], "basis": r["basis"], "reason": r["reason"],
            "set_by": r["set_by"], "set_at": r["set_at"]} if r else None


def current(project_id, conn=None):
    """目前的來源。沒有任何紀錄（不應該發生）時回傳未知。"""
    sql = "SELECT * FROM project_data_sources WHERE project_id=? ORDER BY id DESC LIMIT 1"
    if conn is not None:
        r = conn.execute(sql, (project_id,)).fetchone()
    else:
        with read() as c:
            r = c.execute(sql, (project_id,)).fetchone()
    return _row(r) or {"rev": None, "data_type": "未知", "basis": "沒有來源紀錄", "reason": None, "set_by": "系統", "set_at": None}


def history(project_id):
    with read() as c:
        return [_row(r) for r in c.execute("SELECT * FROM project_data_sources WHERE project_id=? ORDER BY id", (project_id,))]


def mark_on_create(conn, project_id):
    """建立專題的同一個交易裡呼叫：模擬或展示模式建立的專題補記為模擬。正式模式維持未知，等組長確認。"""
    mode = evaluation.current_type()
    if mode != "真實":
        conn.execute("INSERT INTO project_data_sources (project_id, data_type, basis, set_by, set_at) VALUES (?,?,?,?,?)",
                     (project_id, mode, "獨立測試站建立" if mode=="控制" else "模擬或展示模式建立", "系統", db.now()))


def set_source(project_id, data_type, *, reason="", by="組長", basis="組長確認", expected_rev=None):
    if data_type not in TYPES:
        raise SourceError("資料來源只能是：" + "、".join(TYPES))
    reason = (reason or "").strip()
    if data_type == "真實":
        if not reason:
            raise SourceError("標成真實需要寫原因（例如：實際課程專題，組長本人使用）")
        if evaluation.current_type() != "真實":
            raise SourceError("目前是模擬或展示模式，不能把專題標成真實")
    with transaction() as c:
        if not c.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
            raise SourceError("找不到這個專題")
        cur = current(project_id, conn=c)
        if expected_rev is not None and cur["rev"] != expected_rev:
            raise Conflict("資料來源已經被改過，請重新整理後再試")
        if cur["data_type"] == data_type and (cur["reason"] or "") == reason:
            return cur
        rid = c.execute("INSERT INTO project_data_sources (project_id, data_type, basis, reason, set_by, set_at) VALUES (?,?,?,?,?,?)",
                        (project_id, data_type, basis, reason or None, by, db.now())).lastrowid
        r = c.execute("SELECT * FROM project_data_sources WHERE id=?", (rid,)).fetchone()
        c.execute("INSERT INTO logs (project_id, stage, ts, actor, action, basis, result) VALUES (?,?,?,?,?,?,?)",
                  (project_id, None, db.now(), by, "設定評估資料來源", basis, data_type))
        return _row(r)


# 評估查詢共用：專題目前的來源（SQL 片段，e 是有 project_id 的資料表別名）
CURRENT_SQL = "(SELECT s.data_type FROM project_data_sources s WHERE s.project_id={a}.project_id ORDER BY s.id DESC LIMIT 1)"


def summary(project_id):
    if not db.get_project(project_id):
        return None
    return {"project_id": project_id, "current": current(project_id), "history": history(project_id), "types": list(TYPES),
            "rules": ["新專題一律先是未知，未知不算真實成效", "模擬或展示模式建立的專題自動記為模擬",
                      "標成真實要由組長寫原因，模擬或展示模式下不能標成真實", "紀錄只能新增，不能修改或刪除"]}


def resolve_class(conn, project_id, requested=None):
    """事件、完成、判斷、版本「發生當下」的類別（D6b）。回傳 (類別, 來源紀錄編號, 執行模式)。
    - 專題來源是控制或歷史：就是那個類別（本來就不是真實）
    - 模擬或展示模式：模擬（就算專題標成真實也一樣）
    - 正式模式：專題目前的來源（真實、模擬、未知）。沒有專題時是未知
    - requested 只能把可信程度降低（真實 → 控制、模擬、歷史），不能提高，也不能把未知變成真實"""
    mode = evaluation.current_type()
    src = current(project_id, conn=conn) if project_id else {"data_type": "未知", "rev": None}
    st, rev = src["data_type"], src["rev"]
    if st in ("控制", "歷史"):
        cls = st
    elif mode != "真實":
        cls = "模擬"
    else:
        cls = st
    if requested and requested != "真實" and requested in TYPES and cls in ("真實", "未知"):
        cls = requested
    elif requested and requested != "真實" and requested in ("控制", "歷史") and cls == "模擬":
        cls = requested  # 模擬模式下明示控制或歷史（例如控制實驗）可以，都不是真實
    return cls, rev, mode


def project_of_task(conn, task_id):
    r = conn.execute("SELECT project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
    return r[0] if r else None


def project_of_deliverable(conn, deliverable_id):
    r = conn.execute("SELECT project_id FROM deliverables WHERE id=?", (deliverable_id,)).fetchone()
    return r[0] if r else None
