"""通知引擎：把需要組長知道的事件送到 LINE 或 Windows 通知，並分開記錄每個階段。

- 送出（sent_at）與平台已接受（status＝平台已接受）：LINE 回應 200 才算平台接受，不代表組長已讀
- 已讀（read_at）：LINE 推播無法得知是否已讀，所以保持空白（不推測）。在新版介面打開事件時才記錄
- 已處理、已解決：看 agent_events 的狀態與處理時間（組長在介面上處理），和通知是否送達分開
- 同一個事件、同一個管道只會有一筆通知（去重鍵），不會重複發送
- 失敗（明確被拒絕）可以重試，有上限。結果不明（例如送出後逾時，不知道對方有沒有收到）不會自動重送，避免重複通知
- LINE 需要「notify:line」授權，沒有授權只用 Windows 通知。Agent 只通知組長，不聯絡組員
"""
import os

import db
from core import permissions
from core.tx import RuleViolation, transaction


def channels():
    import notify
    out = []
    if permissions.allowed("notify:line") and notify.line_configured():
        out.append("LINE")
    out.append("Windows")
    return out


def enqueue(event_id, channel=None):
    """為事件建立通知（還沒發送）。回傳通知編號。同一個事件同一個管道已經有通知就回傳原本那一筆。"""
    channel = channel or channels()[0]
    key = f"event:{event_id}:{channel}"
    with transaction() as c:
        row = c.execute("SELECT id FROM notifications WHERE dedup_key=?", (key,)).fetchone()
        if row:
            return row[0]
        return c.execute("INSERT INTO notifications (event_id, channel, dedup_key, created_at) VALUES (?,?,?,?)",
                         (event_id, channel, key, db.now())).lastrowid


def _send(channel, title, body):
    """回傳 ("平台已接受" | "失敗" | "結果不明" | "略過", 說明)。"""
    import notify
    if os.getenv("TEAMLEAD_NO_NOTIFY") == "1":
        return "略過", "展示或測試模式，不發通知"
    if channel == "LINE":
        if not permissions.allowed("notify:line"):
            return "失敗", "沒有 LINE 通知的授權"
        ok, why = notify.send_line(f"【{title}】\n{body}")
        if ok:
            return "平台已接受", ""
        if why.startswith("連不到 LINE：") and "Timeout" in why:
            return "結果不明", why  # 送出後逾時，不知道 LINE 有沒有收到
        return "失敗", why
    ok, why = notify.send_windows(title, body[:250])
    return ("平台已接受", "") if ok else ("失敗", why)


def deliver(notification_id):
    """發送一筆通知。回傳結束狀態。"""
    with transaction() as c:
        n = c.execute("SELECT n.*, e.title, e.detail, e.project_id FROM notifications n JOIN agent_events e ON e.id=n.event_id"
                      " WHERE n.id=?", (notification_id,)).fetchone()
        if not n:
            raise RuleViolation("找不到這筆通知。")
        if n["status"] != "待發送":
            return n["status"]
        c.execute("UPDATE notifications SET attempts=attempts+1 WHERE id=?", (notification_id,))
    status, why = _send(n["channel"], n["title"], n["detail"] or "")
    with transaction() as c:
        c.execute("UPDATE notifications SET status=?, last_error=?, sent_at=? WHERE id=?",
                  (status, why or None, db.now() if status in ("平台已接受", "結果不明") else None, notification_id))
    if n["project_id"]:
        db.log(n["project_id"], "系統", "通知組長", basis=n["channel"], result=f"{status}：{n['title']}"[:120])
    return status


def deliver_pending(limit=20):
    """發送所有待發送的通知。失敗且還有次數的放回待發送，下次再送。回傳 [(編號, 狀態)]。"""
    out = []
    for n in db.query("SELECT id FROM notifications WHERE status='待發送' ORDER BY id LIMIT ?", (limit,)):
        out.append((n["id"], deliver(n["id"])))
    return out


def retry_failed():
    """把明確失敗、還有次數的通知放回待發送。結果不明的不動。"""
    with transaction() as c:
        cur = c.execute("UPDATE notifications SET status='待發送' WHERE status='失敗' AND attempts < max_attempts")
        return cur.rowcount


def mark_read(event_id):
    """組長在新版介面打開事件時記錄已讀（通知平台本身無法得知是否已讀）。"""
    with transaction() as c:
        c.execute("UPDATE notifications SET read_at=? WHERE event_id=? AND read_at IS NULL", (db.now(), event_id))


def lifecycle(event_id):
    """一個事件的完整狀態：通知是否送出、平台是否接受、是否已讀、是否已處理，各自分開。"""
    e = db.query("SELECT * FROM agent_events WHERE id=?", (event_id,))
    if not e:
        return None
    e = e[0]
    ns = db.query("SELECT channel, status, sent_at, read_at, attempts, last_error FROM notifications WHERE event_id=? ORDER BY id",
                  (event_id,))
    return {"event": event_id, "title": e["title"], "notifications": ns,
            "sent": any(n["sent_at"] for n in ns), "accepted": any(n["status"] == "平台已接受" for n in ns),
            "read": any(n["read_at"] for n in ns), "handled": e["status"] in ("已處理", "已忽略"),
            "resolved_at": e["resolved_at"], "needs_action": bool(e["needs_action"])}
