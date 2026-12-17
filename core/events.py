"""Agent 事件（待處理）與確認請求。需要使用者決定的事都在這裡，Agent 不會代替使用者決定。"""
import db
from core.tx import RuleViolation, transaction


def emit(title, kind, *, project_id=None, task_id=None, job_id=None, detail=None, needs_action=False, conn=None,
         dedup_key=None):
    """新增事件。給 dedup_key 時，同一個鍵已經有事件就回傳原本那一筆（同一件事不重複提醒）。"""
    with transaction(conn=conn) as c:
        if dedup_key:
            row = c.execute("SELECT id FROM agent_events WHERE dedup_key=?", (dedup_key,)).fetchone()
            if row:
                return row[0]
        return c.execute("INSERT INTO agent_events (project_id, task_id, job_id, kind, title, detail, needs_action, status, created_at,"
                         " dedup_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (project_id, task_id, job_id, kind, title, detail, int(needs_action),
                          "待處理" if needs_action else "資訊", db.now(), dedup_key)).lastrowid


def resolve(event_id, by="組長", status="已處理", conn=None):
    with transaction(conn=conn) as c:
        cur = c.execute("UPDATE agent_events SET status=?, resolved_at=?, resolved_by=? WHERE id=? AND status='待處理'",
                        (status, db.now(), by, event_id))
        if cur.rowcount != 1:
            raise RuleViolation("這個待處理事項已經處理過或不存在。")


def pending(project_id=None):
    sql = "SELECT * FROM agent_events WHERE status='待處理'" + (" AND project_id=?" if project_id else "") + " ORDER BY id DESC"
    return db.query(sql, (project_id,) if project_id else ())


def request_approval(action, summary, *, job_id=None, event_id=None, conn=None):
    with transaction(conn=conn) as c:
        return c.execute("INSERT INTO approvals (job_id, event_id, action, summary, status, requested_at) VALUES (?,?,?,?,'待確認',?)",
                         (job_id, event_id, action, summary, db.now())).lastrowid


def decide(approval_id, approve, by="組長", reason=None, conn=None):
    with transaction(conn=conn) as c:
        cur = c.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=?, reason=? WHERE id=? AND status='待確認'",
                        ("核准" if approve else "拒絕", by, db.now(), reason, approval_id))
        if cur.rowcount != 1:
            raise RuleViolation("這個確認請求已經決定過或不存在。")
