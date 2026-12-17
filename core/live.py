"""即時同步（SSE 的資料來源）：找出上次之後有變動的工作、待處理事項、對話訊息。

和網頁框架無關，伺服器每隔幾秒呼叫一次 Tracker.poll()，把回傳的事件用 SSE 送出。
連線建立時只記下目前的狀態，不重送歷史（歷史用一般的 GET API 讀）。資料庫需要升級或維護中時不讀資料庫。
"""
import db


class Tracker:
    def __init__(self, conversation_id=None):
        self.conversation_id = conversation_id
        self.jobs = None
        self.pending = None
        self.msgs = None
        self.first = True

    def _jobs(self):
        rows = db.query("SELECT j.id, j.kind, j.status, j.rev, j.attempts, j.max_attempts, j.project_id,"
                        " (SELECT name FROM job_steps s WHERE s.job_id=j.id ORDER BY seq DESC LIMIT 1) AS step"
                        " FROM jobs j WHERE j.status IN ('待執行','執行中','等待確認')"
                        " OR j.finished_at >= datetime('now','localtime','-10 minutes') ORDER BY j.id DESC LIMIT 100")
        return {r["id"]: dict(r) for r in rows}

    def _pending(self):
        e = db.query("SELECT COUNT(*) n, MAX(id) m FROM agent_events WHERE status='待處理'")[0]
        c = db.query("SELECT COUNT(*) n, MAX(id) m FROM confirmations WHERE status='待確認'")[0]
        return {"count": e["n"], "latest_id": e["m"], "confirmations": c["n"], "latest_confirmation_id": c["m"]}

    def _msgs(self):
        if not self.conversation_id:
            return {}
        rows = db.query("SELECT id, role, status, text, error, updated_at, rev FROM messages WHERE conversation_id=?"
                        " ORDER BY id DESC LIMIT 50", (self.conversation_id,))
        return {r["id"]: dict(r) for r in rows}

    def poll(self):
        """回傳 [(事件名稱, 資料)]。第一次只記錄目前狀態，不送事件。"""
        out = []
        jobs, pending, msgs = self._jobs(), self._pending(), self._msgs()
        if not self.first:
            for jid, j in sorted(jobs.items()):
                old = self.jobs.get(jid)
                if not old or old["rev"] != j["rev"] or old["step"] != j["step"]:
                    out.append(("job", {k: j[k] for k in ("id", "kind", "status", "step", "attempts", "max_attempts", "project_id")}))
            if pending != self.pending:
                out.append(("pending", pending))
            for mid, m in sorted(msgs.items()):
                old = self.msgs.get(mid)
                if old and old["rev"] == m["rev"]:
                    continue
                prev = old["text"] if old else ""
                delta = m["text"][len(prev):] if m["text"].startswith(prev) else m["text"]
                out.append(("chat", {"conversation_id": self.conversation_id, "message_id": mid, "role": m["role"],
                                     "status": m["status"], "delta": delta, "replace": not m["text"].startswith(prev),
                                     "text_length": len(m["text"]), "message_rev": m["rev"],
                                     "done": m["status"] in ("完成", "中止", "失敗"),
                                     "error": m["error"]}))
        self.jobs, self.pending, self.msgs, self.first = jobs, pending, msgs, False
        return out
