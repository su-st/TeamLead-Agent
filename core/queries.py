"""給畫面用的唯讀查詢。新前端與之後的 Streamlit 都可以共用，全部經由唯讀連線，不會寫入。

任務在畫面上的三種狀態：
- 已完成：有正式完成紀錄（組長確認、硬性驗收標準在確切版本上達成）
- 待確認：實際狀態顯示已完成或待檢查，但還沒有正式完成，需要組長確認
- 其他：顯示實際狀態（未開始、進行中、修改中）
正式進度只看正式完成，不混入待確認的成果。
"""
import os

import json

import db
from core import intake, completion, migrations, paths, progress
from core.tx import read

CONFIRM_STATES = ("完成", "待檢查")


def status():
    """即時狀態：資料庫版本、是否維護中、資料有沒有變動（用檔案修改時間判斷，任何寫入都會改變）。"""
    import maintenance
    lock = maintenance.status(db.DATA_DIR)
    out = {"maintenance": (lock or {}).get("reason") if lock else None, "db_exists": db.DB_PATH.exists()}
    if lock or not out["db_exists"]:
        return {**out, "schema": None, "latest": migrations.LATEST, "stamp": None}
    import sqlite3
    try:
        with maintenance.activity(db.DATA_DIR, "狀態"):  # 和其他讀寫一樣登記，維護開始後就不再碰資料庫
            st = os.stat(db.DB_PATH)
            conn = sqlite3.connect(f"file:{db.DB_PATH.as_posix()}?mode=ro", uri=True)
            try:
                v = conn.execute("PRAGMA user_version").fetchone()[0]
                try:
                    migrations.require_compatible(conn)
                    problem = None
                except migrations.SchemaMismatch as e:
                    problem = str(e)
            finally:
                conn.close()
    except maintenance.MaintenanceLocked:
        lock = maintenance.status(db.DATA_DIR) or {}
        return {**out, "maintenance": lock.get("reason", "維護中"), "schema": None, "latest": migrations.LATEST, "stamp": None}
    return {**out, "schema": v, "latest": migrations.LATEST, "needs_migration": problem is not None,
            "schema_problem": problem, "stamp": f"{st.st_mtime_ns}-{st.st_size}"}


def _deadline(c, pid, stage):
    r = c.execute("SELECT deadline, completed_at FROM stages WHERE project_id=? AND stage=?", (pid, stage)).fetchone()
    return (r["deadline"], r["completed_at"]) if r else (None, None)


def _task_state(t, done):
    if done:
        return "已完成"
    if t["status"] in CONFIRM_STATES:
        return "待確認"
    return t["status"] or "未開始"


def list_projects():
    with read() as c:
        out = []
        for p in c.execute("SELECT * FROM projects ORDER BY id").fetchall():
            stage = p["current_stage"]
            deadline, completed = _deadline(c, p["id"], stage)
            topic = c.execute("SELECT topic FROM stages WHERE project_id=? AND stage=?", (p["id"], stage)).fetchone()
            last = c.execute("SELECT MAX(ts) FROM logs WHERE project_id=?", (p["id"],)).fetchone()[0]
            prog = progress.formal_progress(p["id"], stage, conn=c)
            n_tasks = c.execute("SELECT COUNT(*) FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",
                                (p["id"], stage)).fetchone()[0]
            out.append({"id": p["id"], "name": intake.profile(p["id"],c).get("title") or (topic[0] if topic and topic[0] else p["topic"]) or "題目未定",
                        "course": p["course"], "kind": p["kind"], "stage": stage, "deadline": deadline,
                        "completed": bool(completed), "last_activity": last or p["created_at"],
                        "progress": {"status": prog["status"], "value": prog["value"]}, "tasks": n_tasks,
                        "term_id": p["term_label"] or None, "term_label": p["term_label"] or "未設定學期",
                        "non_course": bool(p["non_course"]), "pinned": bool(p["pinned"]),
                        "last_accessed": p["last_accessed_at"], "rev": p["rev"]})
        return out


def project_detail(pid, stage=None):
    with read() as c:
        p = c.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        if not p:
            return None
        stages = [dict(r) for r in c.execute("SELECT stage, deadline, completed_at, topic, tasks_confirmed_at, progress_checked_at FROM stages WHERE project_id=?"
                                             " ORDER BY position, id", (pid,))]
        stage = stage if stage in [s["stage"] for s in stages] else p["current_stage"]
        cur = next((s for s in stages if s["stage"] == stage), {})
        members = [{"id": m["id"], "name": m["name"], "role": m["role"]} for m in c.execute(
            "SELECT id, name, role FROM members WHERE project_id=? AND removed_at IS NULL ORDER BY role DESC, id", (pid,))]
        done = {r[0] for r in c.execute("SELECT task_id FROM task_completions WHERE " + completion.valid_where())}
        recheck = {r[0] for r in c.execute("SELECT task_id FROM task_completions WHERE " + completion.stale_where())}
        tasks = []
        for t in c.execute("SELECT * FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage)):
            tasks.append({"id": t["id"], "code": t["code"], "name": t["name"], "assignees": db.split_refs(t["assignee"]),
                          "due": t["due_date"], "status": t["status"],
                          "state": "需要重新核驗" if t["id"] in recheck else _task_state(t, t["id"] in done)})
        tasks.sort(key=lambda t: (int(t["code"][1:]) if (t["code"] or "")[1:].isdigit() else 9999, t["id"]))
        docs = []
        for d in c.execute("SELECT id, filename, doc_type, source, uploaded_at, path FROM documents WHERE project_id=? AND stage=?"
                           " ORDER BY uploaded_at DESC, id DESC", (pid, stage)):
            try:
                paths.resolve(d["path"], db.DATA_DIR)
                problem = ""
            except paths.PathError as e:
                problem = str(e)
            docs.append({"id": d["id"], "filename": d["filename"], "types": db.doc_types(d), "source": d["source"] or "上傳",
                         "uploaded_at": d["uploaded_at"], "problem": problem})
        goals = [{"code": f"G{i}", "item": g["item"], "criteria": g["criteria"], "status": g["status"]}
                 for i, g in enumerate(c.execute("SELECT * FROM goals WHERE project_id=? AND stage=? AND removed_at IS NULL"
                                                 " ORDER BY position, id", (pid, stage)).fetchall(), 1)]
        logs = [{"ts": r["ts"], "actor": r["actor"], "action": r["action"], "result": (r["result"] or "")[:80]}
                for r in c.execute("SELECT * FROM logs WHERE project_id=? ORDER BY id DESC LIMIT 12", (pid,))]
        tracking = None
        if os.getenv("TEAMLEAD_FORMAL") == "1":
            from background import progress_status
            tracking = progress_status(p, cur)
            from core import tracked_files, shared_word
            tracking['shared']=shared_word.public(c,pid,stage)
            files, versions = tracked_files.evidence(c, pid, stage)
            tracking["files"] = [{k:v for k,v in x.items() if k not in ("sha","key")} for x in files]
            manual = {t[0] for t in c.execute("SELECT id FROM tasks WHERE project_id=? AND stage=? "
                      "AND status_manual=1 AND status='待檢查' AND removed_at IS NULL", (pid,stage))}
            for t in tasks:
                tid=t["id"]
                v=versions.get(tid)
                t["reported"]=tid in manual
                t["submitted_at"]=v["created_at"] if v else None
                t["accepted"]=tid in done
            tracking["warnings"] = [dict(w) for w in c.execute(
                "SELECT task_code, cond, created_at FROM warnings WHERE project_id=? AND stage=? "
                "AND simulated=0 ORDER BY id DESC LIMIT 10", (pid, stage))]
        return {"id": pid, "tracking": tracking, "intake": intake.profile(pid,c), "topic":cur.get("topic") or p["topic"], "name": intake.profile(pid,c).get("title") or cur.get("topic") or p["topic"] or "題目未定", "course": p["course"], "kind": p["kind"],
                "stage": stage, "stages": [s["stage"] for s in stages], "deadline": cur.get("deadline"),
                "completed": bool(cur.get("completed_at")), "members": members, "tasks": tasks, "documents": docs,
                "goals": goals, "logs": logs, "progress": progress.formal_progress(pid, stage, conn=c)}


def task_detail(task_id):
    with read() as c:
        t = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            return None
        goal_ids = [r[0] for r in c.execute("SELECT id FROM goals WHERE project_id=? AND stage=? AND removed_at IS NULL"
                                            " ORDER BY position, id", (t["project_id"], t["stage"]))]
        links = []
        for r in c.execute("SELECT l.goal_id, l.confirmed, g.item, g.removed_at FROM task_goal_links l JOIN goals g ON g.id=l.goal_id"
                           " WHERE l.task_id=?", (task_id,)):
            code = f"G{goal_ids.index(r['goal_id']) + 1}" if r["goal_id"] in goal_ids else "（已移除的目標）"
            links.append({"code": code, "item": r["item"], "confirmed": bool(r["confirmed"])})
        deps = [r[0] or str(r[1]) for r in c.execute(
            "SELECT t.code, t.id FROM task_dependencies d JOIN tasks t ON t.id=d.depends_on_id WHERE d.task_id=?", (task_id,))]
        crit = [{"content": r["content"], "strength": r["strength"]} for r in c.execute(
            "SELECT * FROM acceptance_criteria WHERE task_id=? AND removed_at IS NULL ORDER BY position, id", (task_id,))]
        comp = c.execute("SELECT id, confirmed_at, confirmed_by, stale_at, stale_reason FROM task_completions"
                         " WHERE task_id=? AND revoked_at IS NULL AND confirmed_at IS NOT NULL", (task_id,)).fetchone()
        comp_versions = [{"name": r["name"], "version_no": r["version_no"]} for r in c.execute(
            "SELECT d.name, v.version_no FROM completion_versions cv JOIN deliverable_versions v ON v.id=cv.version_id"
            " JOIN deliverables d ON d.id=v.deliverable_id WHERE cv.completion_id=? ORDER BY d.name", (comp["id"],))] if comp else []
        outputs = [{"name": r["name"], "versions": r["n"]} for r in c.execute(
            "SELECT d.name, (SELECT COUNT(*) FROM deliverable_versions v WHERE v.deliverable_id=d.id) AS n FROM deliverables d"
            " JOIN deliverable_tasks dt ON dt.deliverable_id=d.id WHERE dt.task_id=?", (task_id,))]
        reviews = [{"id": j["id"], "title": j["title"], "status": j["status"], "at": j["created_at"]} for j in c.execute(
            "SELECT id, title, status, created_at FROM jobs WHERE kind='成果送審' AND json_extract(payload, '$.task_id')=?"
            " ORDER BY id DESC LIMIT 5", (task_id,))]
        members = [{"id": m["id"], "name": m["name"]} for m in c.execute(
            "SELECT id, name FROM members WHERE project_id=? AND removed_at IS NULL ORDER BY role DESC, id", (t["project_id"],))]
        return {"id": t["id"], "code": t["code"], "name": t["name"], "description": t["description"] or "",
                "reviews": reviews, "members": members, "project_id": t["project_id"],
                "assignees": db.split_refs(t["assignee"]), "due": t["due_date"], "status": t["status"],
                "state": ("需要重新核驗" if comp and comp["stale_at"] else _task_state(t, bool(comp))), "deliverable": t["deliverable"] or "", "goals": links,
                "depends_on": deps, "criteria": crit, "outputs": outputs, "versions": t["version_no"],
                "completion": ({**dict(comp), "versions": comp_versions} if comp else None)}


def recent_updates(limit=8):
    with read() as c:
        names = {p["id"]: p["topic"] or p["course"] for p in c.execute("SELECT id, topic, course FROM projects")}
        return [{"id": r["id"], "ts": r["ts"], "project": names.get(r["project_id"], "全域"), "project_id": r["project_id"],
                 "action": r["action"], "actor": r["actor"], "actor_type": _actor_type(r["actor"]),
                 "detail_ref": {"type": "project", "id": r["project_id"]} if r["project_id"] else None, "result": r["result"]}
                for r in c.execute("SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,))]


def _actor_type(actor):
    a = actor or ""
    if a == "組長":
        return "組長"
    if "Agent" in a:
        return "Agent"
    return "系統"


# ---------- 分工與執行情況（介面規格 12/13 定案） ----------
def _receipt(c, d):
    """成果接收狀態。沒收到不代表沒開始，連接收管道都無法確認時，不說「尚未繳交」。"""
    v = c.execute("SELECT version_no, created_at FROM deliverable_versions WHERE deliverable_id=? ORDER BY version_no DESC LIMIT 1",
                  (d["id"],)).fetchone()
    if v:
        return "已收到", f"已收到第 {v['version_no']} 版（{v['created_at'][5:16]}）", v["created_at"]
    if d["channel_status"] == "可以確認" and d["channel_checked_at"]:
        return "尚未收到", f"尚未收到（{d['channel'] or '接收管道'}於 {d['channel_checked_at'][5:16]} 確認）", None
    return "無法確認", "無法確認（接收管道的狀態不明，不能認定尚未繳交）", None


def _record(r):
    label = r["source_type"] if r["source_type"] != "組內討論紀錄" else (r["source_label"] or "組內討論紀錄")
    return {"id": r["id"], "summary": r["summary"], "kind": r["kind"], "source": label, "source_type": r["source_type"],
            "source_ref": r["source_ref"], "time": r["source_time"], "evidence": r["evidence"]}


def execution(task_id):
    """任務的分工與執行情況。依實際資料呈現，不估算個人完成百分比或貢獻比例，資訊不足時顯示尚無法判定。
    共同成果與個別成果用同一份資料表達：成果有歸屬成員就是個別成果，沒有就是共同成果，畫面依此自動決定呈現方式。"""
    with read() as c:
        t = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            return None
        delivs = [dict(d) for d in c.execute(
            "SELECT d.* FROM deliverables d JOIN deliverable_tasks dt ON dt.deliverable_id=d.id WHERE dt.task_id=? AND d.status<>'已取消'"
            " ORDER BY d.id", (task_id,))]
        for d in delivs:
            d["receipt"], d["receipt_text"], d["received_at"] = _receipt(c, d)
        shared = [{"id": d["id"], "name": d["name"], "kind": d["kind"], "receipt": d["receipt"], "receipt_text": d["receipt_text"]}
                  for d in delivs if not d["owner_member_id"]]
        comp = c.execute("SELECT stale_at FROM task_completions WHERE task_id=? AND revoked_at IS NULL AND confirmed_at IS NOT NULL",
                         (task_id,)).fetchone()
        people = []
        for a in c.execute("SELECT a.member_id, a.responsibility, m.name, m.role FROM task_assignees a JOIN members m ON m.id=a.member_id"
                           " WHERE a.task_id=? AND a.removed_at IS NULL ORDER BY m.role DESC, m.id", (task_id,)):
            mine = [d for d in delivs if d["owner_member_id"] == a["member_id"]]
            recs = [_record(r) for r in c.execute("SELECT * FROM work_records WHERE task_id=? AND member_id=? ORDER BY source_time DESC, id DESC",
                                                  (task_id, a["member_id"]))]
            help_ = [r for r in recs if r["kind"] == "Agent協助"]
            times = [r["time"] for r in recs] + [d["received_at"] for d in mine if d["received_at"]]
            if comp and not comp["stale_at"]:
                status = "任務已正式完成"
            elif any(d["receipt"] == "已收到" for d in mine):
                status = "已交成果"
            elif any(r["kind"] in ("進展", "成果") for r in recs):
                r0 = next(r for r in recs if r["kind"] in ("進展", "成果"))
                if r0["evidence"] in ("轉述", "推測"):  # 轉述與推測不當成已驗證的事實
                    status = f"可能在進行（只有{r0['source']}的{r0['evidence']}，未經驗證）"
                else:
                    status = f"進行中（依據：{r0['source']}）"
            else:
                status = "尚無法判定"
            progress_note = next((r["summary"] for r in recs if r["kind"] in ("進展", "成果", "問題")), None)
            people.append({"member_id": a["member_id"], "name": a["name"], "role": a["role"],
                           "responsibility": a["responsibility"] or "（任務包還沒有寫這個人的負責內容）",
                           "status": status, "progress": progress_note or "尚無法判定（沒有可靠的工作紀錄）",
                           "updated_at": max(times) if times else None,
                           "deliverables": [{"id": d["id"], "name": d["name"], "receipt": d["receipt"], "receipt_text": d["receipt_text"]}
                                            for d in mine],
                           "agent_help": len(help_), "sources": sorted({r["source"] for r in recs}), "records": len(recs)})
        task_help = [_record(r) for r in c.execute("SELECT * FROM work_records WHERE task_id=? AND member_id IS NULL AND kind='Agent協助'"
                                                   " ORDER BY source_time DESC LIMIT 5", (task_id,))]
        return {"task_id": task_id, "has_shared": bool(shared), "has_individual": any(p["deliverables"] for p in people),
                "shared": shared, "people": people, "agent_help": task_help,
                "unassigned_names": [n for n in db.split_refs(t["assignee"]) if n not in {p["name"] for p in people}]}


def person(task_id, member_id):
    """某位負責人在這個任務的工作紀錄與成果（含共同成果的版本紀錄），每筆附來源、時間與可信程度。"""
    with read() as c:
        m = c.execute("SELECT id, name, role FROM members WHERE id=?", (member_id,)).fetchone()
        if not m:
            return None
        recs = [_record(r) for r in c.execute("SELECT * FROM work_records WHERE task_id=? AND member_id=? ORDER BY source_time DESC, id DESC",
                                              (task_id, member_id))]
        outs = []
        for d in c.execute("SELECT d.* FROM deliverables d JOIN deliverable_tasks dt ON dt.deliverable_id=d.id WHERE dt.task_id=?"
                           " AND d.status<>'已取消' AND (d.owner_member_id=? OR d.owner_member_id IS NULL)", (task_id, member_id)):
            vers = [{"no": v["version_no"], "at": v["created_at"], "author": v["author"], "source": v["source"]}
                    for v in c.execute("SELECT * FROM deliverable_versions WHERE deliverable_id=? ORDER BY version_no DESC", (d["id"],))]
            outs.append({"name": d["name"], "shared": d["owner_member_id"] is None, "versions": vers})
        return {"member": dict(m), "records": recs, "deliverables": outs}


def pending_events():
    with read() as c:
        names = {p["id"]: p["topic"] or p["course"] for p in c.execute("SELECT id, topic, course FROM projects")}
        out = []
        for e in c.execute("SELECT * FROM agent_events WHERE status='待處理' ORDER BY id DESC LIMIT 20").fetchall():
            cid = None
            if (e["dedup_key"] or "").startswith("confirm:"):
                cid = int(e["dedup_key"].split(":", 1)[1])
            elif e["job_id"]:
                row = c.execute("SELECT id FROM confirmations WHERE job_id=? AND status='待確認' ORDER BY id DESC LIMIT 1",
                                (e["job_id"],)).fetchone()
                cid = row["id"] if row else None
            out.append({"id": e["id"], "title": e["title"], "detail": e["detail"], "kind": e["kind"], "project_id": e["project_id"],
                        "project": names.get(e["project_id"], "全域"), "task_id": e["task_id"], "job_id": e["job_id"],
                        "confirmation_id": cid, "at": e["created_at"]})
        return out


def metrics(project_id=None):
    """五項成效指標，依資料類型分開（真實、模擬、控制、歷史不混在一起）。"""
    from core import evaluation
    return {"definition_version": evaluation.DEFINITION, "by_type": evaluation.report(project_id),
            "note": "分母為 0 時顯示資料不足。模擬與控制時鐘的結果只用來驗證計算邏輯，不是實際成效。"}


LEGACY_NOTE = "舊版審核紀錄，只能查看。這些結果沒有經過新核心的正式驗收，不代表任務已完成。"


def legacy_reviews(project_id):
    """舊版 Streamlit 的成果與審核紀錄（唯讀）。"""
    rows = db.query("SELECT id, stage, filename, version_no, author, status, source, created_at, task_codes, review"
                    " FROM submissions WHERE project_id=? ORDER BY id DESC", (project_id,))
    out = []
    for r in rows:
        try:
            rv = json.loads(r["review"] or "{}")
        except ValueError:
            rv = {}
        tally = {}
        for v in rv.values():
            for it in v.get("items", []) if isinstance(v, dict) else []:
                tally[it.get("結果", "無法判斷")] = tally.get(it.get("結果", "無法判斷"), 0) + 1
        out.append({"id": r["id"], "stage": r["stage"], "filename": r["filename"], "version_no": r["version_no"],
                    "author": r["author"], "status": r["status"], "source": r["source"], "created_at": r["created_at"],
                    "task_codes": r["task_codes"], "tally": tally})
    return {"note": LEGACY_NOTE, "items": out}


def legacy_review(sid):
    r = db.query("SELECT id, project_id, stage, filename, version_no, author, status, created_at, review FROM submissions"
                 " WHERE id=?", (sid,))
    if not r:
        return None
    r = r[0]
    try:
        rv = json.loads(r["review"] or "{}")
    except ValueError:
        rv = {}
    tasks = []
    for code, v in rv.items():
        if not isinstance(v, dict):
            continue
        tasks.append({"code": code, "summary": v.get("summary", ""), "model": v.get("model", ""),
                      "items": [{"criterion": it.get("標準", ""), "result": it.get("結果", ""), "quote": it.get("依據", ""),
                                 "suggestion": it.get("修改建議", ""), "mark": it.get("mark", ""), "note": it.get("程式提醒", "")}
                                for it in v.get("items", [])],
                      "style": [{"rule": x.get("規則內容", ""), "original": x.get("原文", ""), "suggestion": x.get("建議", ""),
                                 "mark": x.get("mark", "")} for x in v.get("style", [])]})
    return {"note": LEGACY_NOTE, "id": r["id"], "filename": r["filename"], "version_no": r["version_no"], "stage": r["stage"],
            "author": r["author"], "status": r["status"], "created_at": r["created_at"], "tasks": tasks}
