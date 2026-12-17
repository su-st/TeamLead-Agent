"""今日概況、待處理、通知列表、任務成果與版本（D3，依 Codex 前端需求）。全部是讀取，標讀除外。

分頁一律用不透明的 cursor（字串），前端原樣帶回即可，不要自己組。
優先順序的口徑：需要你決定的事（確認、審核結果）與工作失敗、檔案無法讀取是「高」，
進度預警在任務兩天內截止時是「高」，其他預警是「中」，資訊是「低」。
"""
import json
from datetime import date

import db
from core import notifications

TZ = "Asia/Taipei"
HIGH_KINDS = {"需要確認", "審核結果待確認", "工作失敗", "檔案無法讀取", "需要同意", "需要設定"}
RANK = {"高": 0, "中": 1, "低": 2}


def _page(rows, cursor, limit):
    start = 0
    if cursor:
        try:
            start = int(str(cursor).split(":", 1)[1])
        except (IndexError, ValueError):
            start = 0
    limit = max(1, min(int(limit or 20), 100))
    items = rows[start:start + limit]
    nxt = f"o:{start + limit}" if start + limit < len(rows) else None
    return items, nxt


def _today():
    return date.fromisoformat(db.now()[:10])


def inbox(project_id=None, cursor=None, limit=20):
    """待處理（有分頁，不限 20 筆）。"""
    sql = "SELECT * FROM agent_events WHERE status='待處理'" + (" AND project_id=?" if project_id else "")
    evs = db.query(sql, (project_id,) if project_id else ())
    names = {p["id"]: p["topic"] or p["course"] for p in db.query("SELECT id, topic, course FROM projects")}
    rows = []
    for e in evs:
        cid = None
        if (e["dedup_key"] or "").startswith("confirm:"):
            cid = int(e["dedup_key"].split(":", 1)[1])
        elif e["job_id"]:
            r = db.query("SELECT id FROM confirmations WHERE job_id=? AND status='待確認' ORDER BY id DESC LIMIT 1", (e["job_id"],))
            cid = r[0]["id"] if r else None
        due = None
        if e["task_id"]:
            t = db.query("SELECT due_date FROM tasks WHERE id=?", (e["task_id"],))
            due = t[0]["due_date"] if t else None
        if cid and not due:
            c = db.query("SELECT expires_at FROM confirmations WHERE id=?", (cid,))
            due = c[0]["expires_at"] if c else None
        requires = bool(cid) or e["kind"] in ("需要確認", "審核結果待確認")
        if requires or e["kind"] in HIGH_KINDS:
            pr = "高"
        elif e["kind"] == "進度預警":
            pr = "高" if due and (date.fromisoformat(due[:10]) - _today()).days <= 2 else "中"
        else:
            pr = "中" if e["needs_action"] else "低"
        rows.append({"id": e["id"], "title": e["title"], "detail": e["detail"], "kind": e["kind"], "project_id": e["project_id"],
                     "project": names.get(e["project_id"], "全域"), "task_id": e["task_id"], "job_id": e["job_id"],
                     "confirmation_id": cid, "priority": pr, "due": due, "requires_decision": requires, "created_at": e["created_at"],
                     "link": locate(e, cid)})
    rows.sort(key=lambda r: (RANK[r["priority"]], -r["id"]))
    items, nxt = _page(rows, cursor, limit)
    return {"items": items, "total": len(rows), "requires_decision_total": sum(1 for r in rows if r["requires_decision"]),
            "next_cursor": nxt}


def locate(e, confirmation_id=None):
    """通知或待處理要打開哪裡（D5，通知定位）：對話與訊息、任務、工作、確認。找不到對話時 conversation_id 是 null，
    前端改開任務或確認畫面。只回傳編號，不回傳內容。"""
    conv = msg = None
    cid = confirmation_id
    if cid is None and e["job_id"]:
        r = db.query("SELECT id FROM confirmations WHERE job_id=? ORDER BY id DESC LIMIT 1", (e["job_id"],))
        cid = r[0]["id"] if r else None
    if cid:
        r = db.query("SELECT conversation_id, message_id FROM confirmations WHERE id=?", (cid,))
        if r:
            conv, msg = r[0]["conversation_id"], r[0]["message_id"]
    if msg and not conv:
        r = db.query("SELECT conversation_id FROM messages WHERE id=?", (msg,))
        conv = r[0]["conversation_id"] if r else None
    if not msg and e["job_id"]:  # 對話回覆的工作，或對話裡排入的工作
        r = db.query("SELECT id, conversation_id FROM messages WHERE job_id=? ORDER BY id DESC LIMIT 1", (e["job_id"],))
        if r:
            conv, msg = r[0]["conversation_id"], r[0]["id"]
    if not conv and e["project_id"]:
        r = db.query("SELECT id FROM conversations WHERE project_id=? AND status='使用中' ORDER BY id LIMIT 1", (e["project_id"],))
        conv = r[0]["id"] if r else None
    return {"conversation_id": conv, "message_id": msg, "task_id": e["task_id"], "job_id": e["job_id"], "confirmation_id": cid,
            "target": "message" if msg else ("confirmation" if cid else ("task" if e["task_id"] else ("conversation" if conv else "inbox")))}


def notification_list(unread_only=False, cursor=None, limit=20):
    """通知列表：每個事件一列，送出、平台接受、已讀、已處理分開。"""
    evs = db.query("SELECT e.* FROM agent_events e WHERE EXISTS (SELECT 1 FROM notifications n WHERE n.event_id=e.id) ORDER BY e.id DESC")
    rows = []
    for e in evs:
        life = notifications.lifecycle(e["id"])
        read = life["read"]
        if unread_only and read:
            continue
        importance = "高" if e["needs_action"] or e["kind"] in HIGH_KINDS else "一般"
        rows.append({"event_id": e["id"], "title": e["title"], "kind": e["kind"], "project_id": e["project_id"], "importance": importance,
                     "channels": [{"channel": n["channel"], "status": n["status"], "sent_at": n["sent_at"]} for n in life["notifications"]],
                     "read": read, "read_at": max([n["read_at"] for n in life["notifications"] if n["read_at"]], default=None),
                     "handled": life["handled"], "resolved_at": life["resolved_at"], "created_at": e["created_at"], "link": locate(e)})
    unread = sum(1 for r in rows if not r["read"]) if not unread_only else len(rows)
    items, nxt = _page(rows, cursor, limit)
    return {"items": items, "total": len(rows), "unread_total": unread, "next_cursor": nxt}


def mark_read(event_ids=None, all_events=False):
    if all_events:
        event_ids = [r["event_id"] for r in db.query("SELECT DISTINCT event_id FROM notifications WHERE read_at IS NULL")]
    for eid in event_ids or []:
        notifications.mark_read(int(eid))
    return {"marked": len(event_ids or [])}


def overview(cursor=None, limit=20):
    """今日概況。統計口徑寫在 definitions，時區固定台北。"""
    today = _today()
    projects, in_progress = [], []
    for p in db.query("SELECT * FROM projects ORDER BY id"):
        stages = [{"stage": s["stage"], "deadline": s["deadline"]} for s in db.list_stages(p["id"])]
        cur = next((s for s in stages if s["stage"] == p["current_stage"]), None)
        dl = cur["deadline"] if cur else None
        from core import intake
        projects.append({"id": p["id"], "name": intake.profile(p["id"]).get("title") or p["topic"] or p["course"], "course": p["course"], "stage": p["current_stage"],
                         "deadline": dl, "days_left": (date.fromisoformat(dl) - today).days if dl else None, "stages": stages,
                         "pinned": bool(p["pinned"]), "term_label": p["term_label"]})
        for t in db.list_tasks(p["id"], p["current_stage"]):
            if t["status"] in ("完成",):
                continue
            from core import acceptance
            if acceptance.active_completion(t["id"]):
                continue
            in_progress.append({"task_id": t["id"], "project_id": p["id"], "code": t["code"], "name": t["name"], "status": t["status"],
                                "assignee": t["assignee"], "due": t["due_date"],
                                "overdue": bool(t["due_date"]) and t["due_date"] < today.isoformat()})
    in_progress.sort(key=lambda x: (x["due"] or "9999", x["task_id"]))
    items, nxt = _page(in_progress, cursor, limit)
    inb = inbox(limit=1)
    return {"timezone": TZ, "generated_at": db.now(), "today": today.isoformat(),
            "definitions": {"in_progress_tasks": "目前階段還沒有正式完成（新核心確認）的任務，不含已移除的任務",
                            "overdue": "截止日早於今天而且還沒有正式完成",
                            "pending": "待處理事項（需要你處理或知道的事），不含已處理與已忽略",
                            "requires_decision": "需要你按確認或審核確認的事"},
            "counts": {"projects": len(projects), "in_progress_tasks": len(in_progress),
                       "overdue_tasks": sum(1 for x in in_progress if x["overdue"]), "pending": inb["total"],
                       "requires_decision": inb["requires_decision_total"]},
            "projects": projects, "in_progress": {"items": items, "total": len(in_progress), "next_cursor": nxt}}


def task_outputs(task_id):
    """任務的成果與版本明細：編號、來源、雜湊值、作者、審核與工作、驗收。不依名稱推定版本或審核。"""
    t = db.query("SELECT id, project_id FROM tasks WHERE id=?", (task_id,))
    if not t:
        return None
    out = []
    for d in db.query("SELECT d.* FROM deliverables d JOIN deliverable_tasks dt ON dt.deliverable_id=d.id WHERE dt.task_id=? ORDER BY d.id",
                      (task_id,)):
        vers = []
        for v in db.query("SELECT v.*, f.original_name FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id"
                          " WHERE v.deliverable_id=? ORDER BY v.version_no DESC", (d["id"],)):
            jobs_ = [r["id"] for r in db.query("SELECT id FROM jobs WHERE json_extract(payload,'$.version_id')=?", (v["id"],))]
            rv = db.query("SELECT id, reviewer, status, model FROM reviews WHERE version_id=? ORDER BY id DESC LIMIT 1", (v["id"],))
            res = db.query("SELECT criterion_id, result, decided_by FROM acceptance_results WHERE version_id=? AND task_id=?"
                           " AND superseded_at IS NULL", (v["id"], task_id))
            vers.append({"version_id": v["id"], "version_no": v["version_no"], "source": v["source"], "file_name": v["original_name"],
                         "sha256": v["sha256"], "author": v["author"], "uploaded_by": v["uploaded_by"],
                         "uploaded_by_note": None if v["uploaded_by"] else "D4 以前的版本沒有記錄上傳者，作者是送審時填寫的實際作者",
                         "based_on_id": v["based_on_id"], "created_at": v["created_at"], "job_ids": jobs_,
                         "review": {"id": rv[0]["id"], "reviewer": rv[0]["reviewer"], "status": rv[0]["status"],
                                    "mock": rv[0]["model"] == "mock"} if rv else None,
                         "acceptance": [dict(r) for r in res]})
        tids = [r["task_id"] for r in db.query("SELECT task_id FROM deliverable_tasks WHERE deliverable_id=?", (d["id"],))]
        out.append({"deliverable_id": d["id"], "name": d["name"], "kind": d["kind"], "status": d["status"],
                    "shared": d["owner_member_id"] is None, "owner_member_id": d["owner_member_id"], "channel": d["channel"],
                    "task_ids": tids, "versions": vers})
    return {"task_id": task_id, "deliverables": out}
