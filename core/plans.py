"""題目共識、目標、分工、任務包的新核心服務（方案 C 移植）。

- 會呼叫模型的步驟（題目建議、產生目標、規劃分工）都是背景工作，由 worker 執行。
  組合提示時讀進來的文件自動成為宣告的資料來源（provenance.reading），閘道依此檢查授權
- 定案一律經過統一確認（core/confirmations）：題目 topic.confirm、目標 goals.confirm、分工 tasks.confirm。
  確認建立時記下資料版本快照，執行前再比對一次，期間被修改就過期，不用舊內容定案
- 修改一律帶讀取時的版本快照（base），被別處改過就拒絕（StaleWrite，API 回 409），不會蓋掉別人的修改（S5）
- 舊版 Agent 的提示組合與解析沿用（agents/topic_agent、main_agent），特性測試保證行為不變
"""
import json

import db
import planning as pl
from core import confirmations, evaluation, jobs, provenance, worker
from core.tx import RuleViolation, StaleWrite

JOB_TOPIC = "題目建議"
JOB_GOALS = "產生目標"
JOB_SPLIT = "規劃分工"


def _stage_check(pid, stage):
    p = db.get_project(pid)
    if not p:
        raise RuleViolation("找不到這個專題。")
    if not db.get_stage(pid,stage):
        raise RuleViolation("請選擇本專題已建立的階段。")
    return p


def _run_now(jid, run):
    if run:
        worker.run_specific(jid)
    return jid


# ---------- 讀取 ----------
def _carried(task_id):
    r = db.query("SELECT from_stage, from_id, mode FROM stage_links WHERE kind='任務' AND to_id=?", (task_id,))
    return dict(r[0]) if r else None


def overview(pid, stage):
    """題目、目標、分工、任務包的目前狀態與版本快照（修改時要帶回 base）。"""
    p = _stage_check(pid, stage)
    st = db.get_stage(pid, stage)
    t = db.stage_topic(pid, stage)
    goals = db.list_goals(pid, stage)
    tasks = db.list_tasks(pid, stage)
    cands = json.loads(st["topic_candidates"] or "null") if st else None
    return {
        "project_id": pid, "stage": stage, "kind": p["kind"],
        "topic": {"topic": t["topic"], "note": t["note"], "risks": t["risks"], "candidates": (cands or {}).get("候選題目", []),
                  "questions": (cands or {}).get("需要組長確認的事", [])},
        "goals": [{"id": g["id"], "code": f"G{i}", "item": g["item"], "criteria": g["criteria"], "source": g["source"],
                   "basis": g["basis"], "status": g["status"], "rev": g["rev"]} for i, g in enumerate(goals, 1)],
        "goals_base": db.snapshot("goals", pid, stage),
        "goals_confirmed_at": st["goals_confirmed_at"] if st else None,
        "tasks": [{"id": x["id"], "code": x["code"], "name": x["name"], "task_type": x["task_type"], "line": x["line"],
                   "phase": x["phase"], "goal_refs": x["goal_refs"], "description": x["description"], "criteria": x["criteria"],
                   "deliverable": x["deliverable"], "assignee": x["assignee"], "due_date": x["due_date"],
                   "workload": x["workload"], "workload_basis": x["workload_basis"],
                   "workload_basis_missing": bool(x["workload"]) and not (x["workload_basis"] or "").strip(),
                   "carried_from": _carried(x["id"]), "rev": x["rev"]} for x in tasks],
        "tasks_base": db.snapshot("tasks", pid, stage),
        "tasks_confirmed_at": st["tasks_confirmed_at"] if st else None,
        "phases": pl.load_list(st, "phases") if st else [], "lines": pl.load_list(st, "lines") if st else [],
        "uncovered_goals": _uncovered(pid, stage),
        "pending_confirmations": confirmations.pending(pid),
    }


def _uncovered(pid, stage):
    goals = db.list_goals(pid, stage)
    tasks = db.list_tasks(pid, stage)
    if not tasks:
        return []
    covered = set()
    for t in tasks:
        covered |= set(db.split_refs(t["goal_refs"] or ""))
    return [f"G{i}" for i, _ in enumerate(goals, 1) if f"G{i}" not in covered]


def _same_base(table, pid, stage, base):
    cur = {b["id"]: b["rev"] for b in db.snapshot(table, pid, stage)}
    if cur != {int(b["id"]): int(b["rev"]) for b in base}:
        raise StaleWrite(("目標" if table == "goals" else "任務") + "在確認建立後已經被修改。")


# ---------- 題目 ----------
def request_topic_suggestions(pid, stage, feedback="", by="組長", run=False, key=None):
    _stage_check(pid, stage)
    jid, _ = jobs.create(JOB_TOPIC, f"{stage}題目建議", project_id=pid, created_by=by, idempotency_key=key,
                         payload={"project_id": pid, "stage": stage, "feedback": (feedback or "").strip()})
    return _run_now(jid, run)


def _topic_job(ctx):
    from agents import topic_agent
    p = ctx.payload
    ctx.beat()
    with provenance.flow(), provenance.reading():
        data = topic_agent.suggest(p["project_id"], p["stage"], p.get("feedback", ""))
    return {"status": "完成", "result": {"candidates": [c["題目"] for c in data["候選題目"]]}}


def propose_topic(pid, stage, topic, note="", risks=(), source="組長自訂", entry="任務頁", conversation_id=None, message_id=None,
                  key=None):
    """選定題目，建立確認（還沒定案）。"""
    _stage_check(pid, stage)
    topic = (topic or "").strip()
    if not topic:
        raise RuleViolation("請填寫題目。")
    cur = db.stage_topic(pid, stage)
    payload = {"scope": {"stage": stage}, "project_id": pid, "stage": stage, "topic": topic, "note": (note or "").strip(),
               "risks": list(risks or []), "source": source, "before": cur["topic"]}
    return confirmations.request("topic.confirm", f"{stage}題目定為「{topic}」", payload, project_id=pid, source_entry=entry,
                                 impact=["題目", "之後產生的目標與分工"], conversation_id=conversation_id, message_id=message_id,
                                 dedup_key=key)


def _topic_check(p):
    if db.stage_topic(p["project_id"], p["stage"])["topic"] != p["before"]:
        raise StaleWrite("題目在確認建立後已經被修改。")


def _topic_exec(p, by):
    db.set_topic(p["project_id"], p["stage"], p["topic"], p["note"], p["risks"], source=p["source"])
    db.log(p["project_id"], by, "確認題目", result=p["topic"], stage=p["stage"])
    return {"topic": p["topic"]}


# ---------- 目標 ----------
def request_goals(pid, stage, feedback="", by="組長", entry="任務頁", conversation_id=None, run=False, key=None):
    _stage_check(pid, stage)
    jid, _ = jobs.create(JOB_GOALS, f"{stage}產生目標", project_id=pid, created_by=by, idempotency_key=key,
                         payload={"project_id": pid, "stage": stage, "feedback": (feedback or "").strip(), "entry": entry,
                                  "conversation_id": conversation_id})
    return _run_now(jid, run)


def _goals_job(ctx):
    from agents import main_agent
    p = ctx.payload
    if not ctx.done("generated"):
        ctx.beat()
        with provenance.flow(), provenance.reading():
            main_agent.set_goals(p["project_id"], p["stage"], p.get("feedback", ""))
        db.update_stage(p["project_id"], p["stage"], goals_confirmed_at=None)
        ctx.save("generated")
    cid = request_goal_confirmation(p["project_id"], p["stage"], entry=p.get("entry") or "系統",
                                    conversation_id=p.get("conversation_id"), job_id=ctx.job_id, key=f"job:{ctx.job_id}")
    return {"status": "完成", "result": {"confirmation_id": cid, "goals": len(db.list_goals(p["project_id"], p["stage"]))}}


def edit_goals(pid, stage, goals, base, by="組長"):
    """修改目標（尚未定案）。base 是讀取時的版本快照，被別處改過就拒絕。回傳新的快照。"""
    _stage_check(pid, stage)
    if base is None:
        raise RuleViolation("修改目標要附上讀取時的版本（base）。")
    rows = []
    for g in goals:
        item = (g.get("item") or "").strip()
        if not item:
            continue
        rows.append({"id": g.get("id"), "item": item, "criteria": (g.get("criteria") or "").strip(),
                     "source": (g.get("source") or "組長新增").strip(), "basis": (g.get("basis") or "").strip()})
    if not rows:
        raise RuleViolation("至少要有一項目標。")
    before = {g["id"]: (g["item"], g["criteria"]) for g in db.list_goals(pid, stage)}
    db.replace_goals(pid, stage, rows, "待確認", by=by, base=base)
    db.update_stage(pid, stage, goals_confirmed_at=None)
    db.log(pid, by, "修改目標清單（尚未確認）", stage=stage)
    after = {g["id"]: (g["item"], g["criteria"]) for g in db.list_goals(pid, stage)}
    changed = [gid for gid in after if gid in before and after[gid] != before[gid]]
    removed = [gid for gid in before if gid not in after]
    return db.snapshot("goals", pid, stage), _goal_impact(pid, stage, changed, removed)


def _goal_impact(pid, stage, changed, removed):
    """目標變更的影響：對應到這些目標的任務、因此需要重新核驗的正式完成、分工需要重新確認。"""
    ids = list(changed) + list(removed)
    tasks = []
    if ids:
        tasks = db.query(f"SELECT DISTINCT t.id, t.code, t.name FROM task_goal_links l JOIN tasks t ON t.id=l.task_id"
                         f" WHERE l.goal_id IN ({','.join('?' * len(ids))}) AND t.removed_at IS NULL", tuple(ids))
    recheck = db.query("SELECT c.task_id, c.stale_reason FROM task_completions c JOIN tasks t ON t.id=c.task_id"
                       " WHERE t.project_id=? AND t.stage=? AND c.revoked_at IS NULL AND c.stale_at IS NOT NULL", (pid, stage))
    st = db.get_stage(pid, stage)
    return {"changed_goals": changed, "removed_goals": removed, "affected_tasks": tasks,
            "recheck_completions": recheck, "tasks_need_reconfirm": bool(db.list_tasks(pid, stage)) and not st["tasks_confirmed_at"]}


def request_goal_confirmation(pid, stage, entry="任務頁", conversation_id=None, message_id=None, job_id=None, key=None):
    goals = db.list_goals(pid, stage)
    if not goals:
        raise RuleViolation("這個階段還沒有目標。")
    payload = {"scope": {"stage": stage}, "project_id": pid, "stage": stage, "base": db.snapshot("goals", pid, stage)}
    return confirmations.request("goals.confirm", f"確認{stage}的 {len(goals)} 項目標", payload, project_id=pid,
                                 source_entry=entry, impact=["目標", "分工與審核的依據"], conversation_id=conversation_id,
                                 message_id=message_id, job_id=job_id, dedup_key=key)


def _consensus_items(pid, stage, source):
    import re
    from core import chat
    row=confirmations.get(source)
    if (not row or row["project_id"]!=pid or row["action"]!=chat._CONSENSUS
            or row["status"]!="已執行" or not row["executed_at"]
            or (row["result"] or {}).get("stage")!=stage or row["payload"]["stage"]!=stage):
        raise RuleViolation("請指定本專題目前階段已核准的正式共識。")
    chat._check_consensus(row["payload"])
    lines=[x.strip() for x in row["result"]["content"].splitlines() if x.strip()]
    headers=[i for i,x in enumerate(lines) if re.fullmatch(re.escape(stage)+r"研究目標如下[：:]",x)]
    if len(headers)!=1:
        raise RuleViolation("無法辨識本階段唯一的研究目標清單。")
    items=[]
    for i,line in enumerate(lines[headers[0]+1:],1):
        m=re.fullmatch(fr"{i}[.．、]\s*(.+)",line)
        if not m or not m[1].strip() or m[1].strip() in items:
            raise RuleViolation("目標有缺號、重複或非清單文字，未轉入。")
        items.append(m[1].strip())
    if not items:
        raise RuleViolation("共識中沒有編號目標。")
    return items


def propose_consensus_goals(pid,source,cid,mid):
    stage=db.get_project(pid)["current_stage"]
    items=_consensus_items(pid,stage,source)
    st=db.get_stage(pid,stage)
    p=dict(project_id=pid,stage=stage,scope={"stage":stage},base=[],consensus_id=source,
           items=items,stage_rev=st["rev"],tasks_base=db.snapshot("tasks",pid,stage))
    _goals_check(p)
    impact=[f"G{i}　{x}" for i,x in enumerate(items,1)]
    impact.append("首次補入並確認目標，保留目前分工。不推定研究問題、驗收標準或任務對應。")
    for r in confirmations.pending(pid):
        if r["action"]=="goals.confirm":
            old=confirmations.get(r["id"])["payload"]
            if old==p:
                return r["id"],impact
            if old["stage"]==stage:
                raise RuleViolation("此階段另有待確認的目標，請先處理。")
    target=confirmations.request("goals.confirm",f"從共識 #{source} 補入並確認{stage}的 {len(items)} 項研究目標",
        p,project_id=pid,source_entry="對話",conversation_id=cid,message_id=mid,impact=impact,
        dedup_key=f"chat:{mid}:consensus-goals",replace_pending=False)
    return target,impact


def _goals_check(p):
    if "consensus_id" in p:
        pid,stage=p["project_id"],p["stage"]
        if _consensus_items(pid,stage,p["consensus_id"])!=p["items"]:
            raise StaleWrite("共識內容已變動，請重新核對。")
        st=db.get_stage(pid,stage)
        if (st["rev"]!=p["stage_rev"] or st["goals_confirmed_at"] or p["base"]
                or db.query("SELECT 1 FROM goals WHERE project_id=? AND stage=? LIMIT 1",(pid,stage))):
            raise StaleWrite("階段已有目標紀錄或狀態已變動，不重複新增或覆蓋。")
        _same_base("tasks",pid,stage,p["tasks_base"])
        if any(t["goal_refs"] for t in db.list_tasks(pid,stage)):
            raise RuleViolation("任務已有目標編號，無法直接補入。")
    _same_base("goals", p["project_id"], p["stage"], p["base"])


def _goals_exec(p, by):
    pid, stage = p["project_id"], p["stage"]
    if "consensus_id" in p:
        # First backfill only. Existing assignments and coverage stay untouched.
        from core.tx import transaction
        basis=f"正式共識 #{p['consensus_id']}"
        rows=[dict(item=item,source="正式共識",basis=basis) for item in p["items"]]
        with transaction() as c:
            confirmations.guard(c)
            _goals_check(p)
            db.replace_goals(pid,stage,rows,"已確認",by=by,connection=c)
            c.execute("UPDATE stages SET goals_confirmed_at=?,rev=rev+1 WHERE project_id=? AND stage=?",
                      (db.now(),pid,stage))
            c.execute("INSERT INTO logs(project_id,stage,ts,actor,action,basis,result) VALUES (?,?,?,?,'確認目標',?,?)",
                      (pid,stage,db.now(),by,basis,f"{len(rows)} 項"))
        return {"goals":len(rows),"consensus_id":p["consensus_id"]}
    rows = [dict(g) for g in db.list_goals(pid, stage)]
    db.replace_goals(pid, stage, rows, "已確認", by=by, base=p["base"])
    evaluation.goal_confirmation(pid, stage)
    db.update_stage(pid, stage, goals_confirmed_at=db.now())
    if db.list_tasks(pid, stage):  # 目標變了，分工要重新確認涵蓋情況
        db.update_stage(pid, stage, tasks_confirmed_at=None)
    db.log(pid, by, "確認目標", basis="統一確認", result=f"{len(rows)} 項", stage=stage)
    return {"goals": len(rows)}


def reopen_goals(pid, stage, by="組長"):
    _stage_check(pid, stage)
    db.replace_goals(pid, stage, [dict(g) for g in db.list_goals(pid, stage)], "待確認", by=by)
    db.update_stage(pid, stage, goals_confirmed_at=None)
    db.log(pid, by, "重新開啟目標編輯", stage=stage)
    return db.snapshot("goals", pid, stage)


# ---------- 分工 ----------
def request_split(pid, stage, feedback="", by="組長", entry="任務頁", conversation_id=None, run=False, key=None):
    st = db.get_stage(_stage_check(pid, stage)["id"], stage)
    if not st or not st["goals_confirmed_at"]:
        raise RuleViolation("要先確認目標才能規劃分工。")
    jid, _ = jobs.create(JOB_SPLIT, f"{stage}規劃分工", project_id=pid, created_by=by, idempotency_key=key,
                         payload={"project_id": pid, "stage": stage, "feedback": (feedback or "").strip(), "entry": entry,
                                  "conversation_id": conversation_id})
    return _run_now(jid, run)


def _split_job(ctx):
    from agents import main_agent
    p = ctx.payload
    pid, stage = p["project_id"], p["stage"]
    if not ctx.done("generated"):
        ctx.beat()
        with provenance.flow(), provenance.reading():
            new = main_agent.split_tasks(pid, stage, p.get("feedback", ""))
        _apply_phase_dues(pid, stage, new)
        db.replace_tasks(pid, stage, new, by="主控Agent")
        db.update_stage(pid, stage, tasks_confirmed_at=None, coverage_notes=None, leader_pick=None, lots_confirmed_at=None,
                        lottery_done_at=None)  # 沿用舊版：重新規劃後負責線挑選與抽籤重來
        ctx.save("generated")
    cid = request_task_confirmation(pid, stage, entry=p.get("entry") or "系統", conversation_id=p.get("conversation_id"),
                                    job_id=ctx.job_id, key=f"job:{ctx.job_id}")
    return {"status": "完成", "result": {"confirmation_id": cid, "tasks": len(db.list_tasks(pid, stage))}}


def _apply_phase_dues(pid, stage, tasks):
    """沿用舊版：依各階段工作量分配階段截止日，寫回階段清單與每個任務的截止日。組員截止日已過就不分配。"""
    from datetime import date
    st = db.get_stage(pid, stage)
    phases = pl.load_list(st, "phases")
    bs = pl.buffer_status(st, group=db.get_project(pid)["kind"] == "小組")
    if not bs.get("member_due") or bs["member_due"] < date.today() or not phases:
        return ""
    dues, msg = pl.phase_dues(tasks, phases, bs["member_due"])
    for ph in phases:
        ph["due"] = dues[ph["name"]].isoformat()
    for t in tasks:
        if t.get("phase") in dues:
            t["due_date"] = dues[t["phase"]].isoformat()
    db.update_stage(pid, stage, phases=json.dumps(phases, ensure_ascii=False))
    return msg


def edit_tasks(pid, stage, tasks, base, by="組長"):
    _stage_check(pid, stage)
    if base is None:
        raise RuleViolation("修改任務要附上讀取時的版本（base）。")
    allowed = {"id", "code", "name", "task_type", "line", "phase", "goal_refs", "description", "criteria", "deliverable",
               "assignee", "due_date", "workload", "workload_basis", "lot"}
    rows = []
    for t in tasks:
        row = {k: t[k] for k in t if k in allowed}
        if not (row.get("name") or "").strip():
            continue
        rows.append(row)
    before = {t["id"] for t in db.list_tasks(pid, stage)}
    db.replace_tasks(pid, stage, rows, by=by, base=base)
    db.update_stage(pid, stage, tasks_confirmed_at=None)
    db.log(pid, by, "修改分工（尚未確認）", stage=stage)
    after = {t["id"] for t in db.list_tasks(pid, stage)}
    recheck = db.query("SELECT c.task_id, c.stale_reason FROM task_completions c JOIN tasks t ON t.id=c.task_id"
                       " WHERE t.project_id=? AND t.stage=? AND c.revoked_at IS NULL AND c.stale_at IS NOT NULL", (pid, stage))
    return db.snapshot("tasks", pid, stage), {"removed_tasks": sorted(before - after), "added_tasks": sorted(after - before),
                                              "recheck_completions": recheck, "uncovered_goals": _uncovered(pid, stage)}


def request_task_confirmation(pid, stage, entry="任務頁", conversation_id=None, message_id=None, job_id=None, key=None):
    tasks = db.list_tasks(pid, stage)
    if not tasks:
        raise RuleViolation("這個階段還沒有任務。")
    payload = {"scope": {"stage": stage}, "project_id": pid, "stage": stage, "base": db.snapshot("tasks", pid, stage),
               "goals_base": db.snapshot("goals", pid, stage)}
    return confirmations.request("tasks.confirm", f"確認{stage}的分工（{len(tasks)} 個任務）", payload, project_id=pid,
                                 source_entry=entry, impact=["分工", "任務包", "預警與審核"], conversation_id=conversation_id,
                                 message_id=message_id, job_id=job_id, dedup_key=key)


def _tasks_check(p):
    _same_base("tasks", p["project_id"], p["stage"], p["base"])
    _same_base("goals", p["project_id"], p["stage"], p["goals_base"])
    missing = _uncovered(p["project_id"], p["stage"])
    if missing:
        raise RuleViolation("還有目標沒有任務負責：" + "、".join(missing) + "。處理完才能確認分工。")


def _tasks_exec(p, by):
    pid, stage = p["project_id"], p["stage"]
    db.update_stage(pid, stage, tasks_confirmed_at=db.now())
    if db.get_project(pid)["kind"] != "小組":
        leader = db.leader_name(pid)
        for t in db.list_tasks(pid, stage):
            db.update_task(t["id"], assignee=leader)
    db.log(pid, by, "確認分工規劃", basis="統一確認", result=f"{len(db.list_tasks(pid, stage))} 個任務", stage=stage)
    return {"tasks": len(db.list_tasks(pid, stage))}


# ---------- 任務包 ----------
def packages(pid, stage):
    """每位負責人的任務包（Markdown）。還有任務沒有負責人時不產生。共同版與個人版分開存放在 D4。"""
    p = _stage_check(pid, stage)
    st = db.get_stage(pid, stage)
    tasks = db.list_tasks(pid, stage)
    if not tasks:
        return {"ready": False, "reason": "還沒有任務。", "packages": []}
    unassigned = [t["code"] for t in tasks if not (t["assignee"] or "").strip()]
    if unassigned:
        return {"ready": False, "reason": "還有任務沒有負責人：" + "、".join(unassigned), "packages": []}
    goals = db.list_goals(pid, stage)
    docs = [d for d in db.list_documents(pid, stage) if db.has_type(d, "作業要求", "評分標準", "範本")]
    phases = pl.load_list(st, "phases")
    by_person = {}
    for t in tasks:
        for name in db.split_refs(t["assignee"]):
            by_person.setdefault(name, []).append(t)
    return {"ready": True, "reason": "", "confirmed": bool(st["tasks_confirmed_at"]),
            "packages": [{"member": name, "markdown": pl.package_md(p, stage, pid, name, ts, tasks, goals, docs, phases)}
                         for name, ts in by_person.items()]}


def _register():
    worker.register(JOB_TOPIC, _topic_job, resumable=True)
    worker.register(JOB_GOALS, _goals_job, resumable=True)
    worker.register(JOB_SPLIT, _split_job, resumable=True)
    confirmations.register("topic.confirm", label="定案題目", check=_topic_check, execute=_topic_exec, idempotent=True,
                           done=lambda p, r: db.stage_topic(p["project_id"], p["stage"])["topic"] == p["topic"],
                           alternatives=["改用其他候選題目", "請 Agent 依意見重新提出題目建議"])
    confirmations.register("goals.confirm", label="定案目標", check=_goals_check, execute=_goals_exec, idempotent=True,
                           done=lambda p, r: bool((db.get_stage(p["project_id"], p["stage"]) or {})["goals_confirmed_at"] or "")
                           and (db.get_stage(p["project_id"], p["stage"])["goals_confirmed_at"] or "") >= (r["decided_at"] or ""),
                           alternatives=["修改目標後再確認", "請 Agent 依意見重新產生目標"])
    confirmations.register("tasks.confirm", label="定案分工", check=_tasks_check, execute=_tasks_exec, idempotent=True,
                           done=lambda p, r: (db.get_stage(p["project_id"], p["stage"])["tasks_confirmed_at"] or "") >= (r["decided_at"] or "x"),
                           alternatives=["修改分工後再確認", "請 Agent 依意見重新規劃分工"])


_register()
