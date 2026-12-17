"""監控與其他頁面的讀取 API（D4 下半）：五個核心角色的狀態、我的時程、規則、模型資源、維護、課程文件預覽。
全部只讀，不寫入資料。不知道的數字（例如模型額度）回 null 並寫原因，不估算。
"""
import json
from datetime import date, datetime, timedelta

import db
from core import gate, permissions

from core import roles as taxonomy
from core.roles import ROLES
from core.tx import read

def _ago(hours):
    return (datetime.strptime(db.now(), "%Y-%m-%d %H:%M:%S") - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def _activity(j, now):
    from core.worker import LEASE_SECONDS
    if j["cancel_requested"]:
        return "停止中", "等待工作確認中止"
    if j["status"]=="等待確認":
        return "等待使用者", "需要組長決定"
    if j["status"]=="待執行":
        if j["run_after"] and j["run_after"]>now:
            return "等待重試", "退避至 "+j["run_after"]
        return ("等待復原","重新排隊") if j["attempts"] else ("排隊","等待執行者領取")
    try:
        beat=datetime.fromisoformat(j["heartbeat_at"])
        when=datetime.fromisoformat(now)
        if not timedelta(0)<=when-beat<timedelta(seconds=LEASE_SECONDS) or datetime.fromisoformat(j["lease_until"])<=when:
            return "資料過期","心跳或租約逾期，待核對"
    except (TypeError,ValueError):
        return "未知","缺少有效心跳或租約"
    return ("復原中" if j["attempts"]>1 else "執行中"),None


def agents_status():
    now,day=db.now(),_ago(24)
    prof=gate.profile()
    deps={"模型服務方案":prof["tier"] if prof else None,"外部模型授權":permissions.allowed("model:external"),
          "模擬模式":gate.is_mock()}
    result={name:dict(role=name,description=spec["desc"],last_activity=None,last_checked=now,
                      running=[],queued=[],waiting=[],attention=[],recent_failures=[],recoveries=[],calls=[],tools=[],
                      dependencies=deps.copy(),failures_24h=0,recovered_24h=0)
            for name,spec in ROLES.items()}
    def touch(r,at):
        if at and (not r["last_activity"] or at>r["last_activity"]):
            r["last_activity"]=at

    with read() as c:
        unknown=set()
        for j in c.execute("SELECT * FROM jobs ORDER BY id DESC"):
            role=taxonomy.JOBS.get(j["kind"])
            if not role:
                unknown.add(j["kind"])
                continue
            r=result[role]
            at=j["finished_at"] or j["heartbeat_at"] or j["started_at"] or j["created_at"]
            touch(r,at)
            item={k:j[k] for k in ("id","kind","title","status","project_id","parent_job_id","depth",
                                    "attempts","heartbeat_at","lease_until","run_after")}
            try:
                task=json.loads(j["payload"] or "{}").get("task_id")
                item["task_id"]=task if type(task) is int else None
            except (ValueError,AttributeError):
                item["task_id"]=None
            if j["status"] in ("失敗","完成","已取消"):
                if at>=day and j["status"]=="失敗":
                    r["failures_24h"]+=1
                    if len(r["recent_failures"])<5:
                        r["recent_failures"].append(dict(item,at=at))
                if at>=day and j["status"]=="完成" and j["attempts"]>1:
                    r["recovered_24h"]+=1
                    if len(r["recoveries"])<5:
                        r["recoveries"].append(dict(item,at=at))
                continue
            activity,reason=_activity(j,now)
            item.update(activity=activity,reason=reason)
            group=("running" if activity in ("執行中","復原中") else "queued" if activity in ("排隊","等待復原")
                   else "waiting" if activity in ("等待使用者","等待重試") else "attention")
            r[group].append(item)

        for x in c.execute("SELECT id,project_id,job_id,purpose,model,mock,status,finished_at FROM model_calls "
                           "WHERE finished_at>=? ORDER BY id DESC",(day,)):
            owner=taxonomy.PURPOSES.get(x["purpose"])
            if owner:
                r=result[owner]
                touch(r,x["finished_at"])
                if len(r["calls"])<8:
                    r["calls"].append(dict(x))
        for x in c.execute("SELECT id,project_id,action,status,requested_at,decided_at,job_id FROM confirmations "
                           "WHERE status='待確認' OR decided_at>=? ORDER BY id DESC",(day,)):
            owner=taxonomy.ACTIONS.get(x["action"])
            if not owner:
                continue
            r=result[owner]
            touch(r,x["decided_at"] or x["requested_at"])
            if x["status"]=="待確認":
                r["waiting"].append(dict(confirmation_id=x["id"],project_id=x["project_id"],job_id=x["job_id"],
                                         kind=x["action"],activity="等待使用者",reason="待決定 #"+str(x["id"])))
        tools=((taxonomy.REVIEW,"核驗","SELECT MAX(created_at) FROM verifications"),
               (taxonomy.LEARN,"記憶版本","SELECT MAX(created_at) FROM memory_versions"),
               (taxonomy.LEARN,"偏好設定","SELECT MAX(changed_at) FROM preference_history"),
               (taxonomy.LEARN,"Skill 測試","SELECT MAX(tested_at) FROM skill_versions"),
               (taxonomy.PLAN,"排程與通知","SELECT MAX(created_at) FROM notifications"),
               (taxonomy.PLAN,"模型預留","SELECT MAX(json_extract(r.value,'$.at')) FROM meta m, "
                "json_each(CASE WHEN m.key LIKE 'model-budget:v1:%' THEN m.value ELSE '{}' END,'$.receipts') r"))
        for role,label,sql in tools:
            at=c.execute(sql).fetchone()[0]
            result[role]["tools"].append(dict(name=label,last_activity=at))
            touch(result[role],at)
        stuck=c.execute("SELECT COUNT(*) FROM confirmations WHERE status IN ('核准','拒絕') "
                        "AND executed_at IS NULL AND lease_until < ?",(now,)).fetchone()[0]
    for r in result.values():
        entries=r["attention"]+r["running"]+r["waiting"]+r["queued"]
        r["activity"]="、".join(dict.fromkeys(i["activity"] for i in entries)) or "未觀測到工作"
        r["waiting_reason"]="、".join(dict.fromkeys(i["reason"] for i in entries if i["reason"])) or None
        r["health"]=("資料過期" if any(i["activity"]=="資料過期" for i in entries)
                     else "未知" if r["attention"] or not r["running"] else "工作心跳有效")
    return {"generated_at":now,"roles":list(result.values()),"unknown_job_kinds":sorted(unknown),
            "confirmations_waiting_recovery":stuck,"watchdog":None,"snapshot_seconds":120}


def advice():
    """Read-only triage. Never infer available provider quota from a local grant."""
    from core import coordination, model_budget
    pending = db.query("SELECT s.slug, v.version_no, v.status, v.tested_at FROM skill_versions v "
                       "JOIN skills s ON s.id=v.skill_id WHERE v.status IN ('候選','測試未通過','測試通過') "
                       "AND v.version_no=(SELECT MAX(version_no) FROM skill_versions WHERE skill_id=v.skill_id) "
                       "ORDER BY v.id DESC LIMIT 21")
    plans=[]
    for project in db.query("SELECT id FROM projects ORDER BY id"):
        pid=project["id"]
        current=model_budget.status(pid)["current"]
        remaining=None
        if current and not current["blocked"]:
            remaining=current["calls"]-current["attempts"]
        plans.append(dict(project_id=pid,calls_remaining=remaining,provider_remaining=None,
                          mode=current["mode"] if current else None,
                          pending=current["pending"] if current else None,
                          reason=current["blocked"] if current else "未核准額度"))
    return dict(candidates=pending[:20],more_candidates=len(pending)>20,plans=plans,
                clashes=coordination.clashes()["clashes"],generated_at=db.now(),automated=False)


def schedule(days=21):
    """我的時程：所有專題的階段截止日與還沒完成的任務截止日（依日期排序），每一筆標出來源。"""
    today = db.now()[:10]
    end = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
    items = []
    for p in db.query("SELECT id, course, topic FROM projects ORDER BY id"):
        for s in db.query("SELECT stage, deadline FROM stages WHERE project_id=? AND deadline IS NOT NULL AND completed_at IS NULL", (p["id"],)):
            if today <= s["deadline"] <= end:
                items.append({"date": s["deadline"], "kind": "階段截止", "project_id": p["id"], "course": p["course"], "title": f"{s['stage']}截止",
                              "source": "專題設定"})
        for t in db.query("SELECT id, code, name, due_date, assignee, status FROM tasks WHERE project_id=? AND removed_at IS NULL"
                          " AND due_date IS NOT NULL AND due_date BETWEEN ? AND ?", (p["id"], today, end)):
            if t["status"] != "完成":
                items.append({"date": t["due_date"], "kind": "任務截止", "project_id": p["id"], "course": p["course"], "task_id": t["id"],
                              "title": f"{t['code']} {t['name']}", "assignee": t["assignee"], "source": "分工表"})
    items.sort(key=lambda x: (x["date"], x["project_id"]))
    return {"from": today, "to": end, "items": items, "note": "其他行程（非專題）還沒有串接行事曆，不在這裡。"}


def rules(project_id=None):
    import rulebook as rb
    rows = rb.project_rules(project_id) if project_id else db.query("SELECT * FROM rules ORDER BY id")
    out = []
    for r in rows:
        n = db.query("SELECT COUNT(*) n, MAX(version_no) v FROM rule_versions WHERE rule_id=?", (r["id"],))[0]
        out.append({"rule_id": r["id"], "content": r["content"], "layer": r["layer"], "form": r.get("form"), "kind": r.get("kind"),
                    "status": r.get("status"), "project_id": r.get("project_id"), "versions": n["n"], "version_no": n["v"],
                    "off_in_project": bool(project_id) and r["id"] in rb.off_ids(project_id)})
    from core import memory
    return {"project_id": project_id, "rules": out, "memory": memory.items(project_id, include_inactive=True),
            "memory_note": "記憶和寫作規則分開存放。記憶只是背景資料，不會變成審核標準（D5）。"}


def resources():
    day, month = _ago(24), db.now()[:7]
    calls = db.query("SELECT status, COUNT(*) n FROM model_calls WHERE started_at>=? GROUP BY status", (day,))
    mock = db.query("SELECT COUNT(*) n FROM model_calls WHERE mock=1 AND started_at LIKE ?", (month + "%",))[0]["n"] if "mock" in {
        r["name"] for r in db.query("PRAGMA table_info(model_calls)")} else None
    prof = gate.profile()
    return {"profile": {"tier": prof["tier"], "provider": prof.get("provider")} if prof else None,
            "calls_24h": {r["status"]: r["n"] for r in calls}, "mock_calls_this_month": mock,
            "quota_remaining": None, "quota_note": "模型服務沒有提供可以查詢的額度，這裡不估算。",
            "cost": None, "cost_note": "額外費用預設為 0，付費方案需要先授權（cost:model）。費用的實際紀錄還沒有串接。"}


def maintenance():
    from core import migrations, queries
    st = queries.status()
    root = db.DATA_DIR.parent / "backups"
    backups = sorted(({"name": p.name, "size": p.stat().st_size} for p in root.glob("*.zip")), key=lambda x: x["name"], reverse=True) \
        if root.exists() else []
    runs = [dict(r) for r in db.query("SELECT id, project_id, mode, status, created_at, finished_at FROM retention_runs ORDER BY id DESC LIMIT 20")]
    return {"schema": st.get("schema"), "latest": migrations.LATEST, "needs_migration": st.get("needs_migration"),
            "backups": backups[:30], "retention_runs": runs,
            "note": "備份、還原、遷移要用命令列工具（tools/backup.py、tools/migrate.py），網頁不提供刪除備份。"}


def document_preview(doc_id):
    r = db.query("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not r:
        return None
    d = r[0]
    types = db.doc_types(d)
    course = bool(types) and set(types) <= set(gate.COURSE_TYPES)
    up = db.query("SELECT id, original_name, uploaded_by, created_at FROM uploads WHERE document_id=?", (doc_id,))
    text = d["text"] or ""
    return {"document_id": d["id"], "project_id": d["project_id"], "stage": d["stage"], "file_name": d["filename"], "types": types,
            "source": d["source"], "source_key": d["source_key"], "sha256": d["sha"], "uploaded_at": d["uploaded_at"],
            "page_range": d.get("page_range"), "text_chars": len(text), "preview": text[:3000],
            "truncated": len(text) > 3000, "from_upload": dict(up[0]) if up else None,
            "authorization": {"course_material": course,
                              "send_to_model": True if course else permissions.allowed("send:content", f"document:{doc_id}"),
                              "note": "老師的課程資料可以去識別後送模型。其他文件要組長授權，含組員內容的還要組員同意。"}}
