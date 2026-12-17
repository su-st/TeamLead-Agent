"""跨階段延續（D4 下半，M6-3）：把期中的目標或任務延續到期末。

- 只在新階段新增，原階段的目標與任務不改（原階段通常已經凍結）
- 延續後的目標與任務在新階段是待確認，一樣要經過目標確認與分工確認，不會自動定案
- 每一筆延續都記在 stage_links（從哪一筆來、延續或修改後延續、誰做的），畫面可以顯示來源
- 任務對應的目標如果也一起延續，會改指到新階段的目標。沒有一起延續的目標不猜，對應留空並列在回傳的 unmapped
- 修改用讀取時的版本快照（base），新階段在這之間被改過就回 409
"""
import db
from core import plans
from core.tx import RuleViolation, transaction


def candidates(pid, from_stage, to_stage):
    if from_stage == to_stage or not db.get_stage(pid,from_stage) or not db.get_stage(pid,to_stage):
        raise RuleViolation("要選兩個不同的階段。")
    linked = {(r["kind"], r["from_id"]) for r in db.query("SELECT kind, from_id FROM stage_links WHERE project_id=? AND to_stage=?",
                                                         (pid, to_stage))}
    gs = db.list_goals(pid, from_stage)
    ts = db.list_tasks(pid, from_stage)
    return {"from_stage": from_stage, "to_stage": to_stage,
            "goals": [{"id": g["id"], "item": g["item"], "status": g["status"], "carried": ("目標", g["id"]) in linked} for g in gs],
            "tasks": [{"id": t["id"], "code": t["code"], "name": t["name"], "goal_refs": t["goal_refs"],
                       "carried": ("任務", t["id"]) in linked} for t in ts],
            "goals_base": db.snapshot("goals", pid, to_stage), "tasks_base": db.snapshot("tasks", pid, to_stage)}


def carry(pid, from_stage, to_stage, goal_ids=(), task_ids=(), goals_base=None, tasks_base=None, by="組長", note=""):
    if not db.get_project(pid):
        raise RuleViolation("找不到這個專題。")
    cand = candidates(pid, from_stage, to_stage)
    src_goals = {g["id"]: dict(g) for g in db.list_goals(pid, from_stage)}
    src_tasks = {t["id"]: dict(t) for t in db.list_tasks(pid, from_stage)}
    goal_ids, task_ids = list(dict.fromkeys(goal_ids)), list(dict.fromkeys(task_ids))
    for g in goal_ids:
        if g not in src_goals:
            raise RuleViolation(f"目標 {g} 不是{from_stage}的目標。")
        if next(x for x in cand["goals"] if x["id"] == g)["carried"]:
            raise RuleViolation(f"目標 {g} 已經延續過了。")
    for t in task_ids:
        if t not in src_tasks:
            raise RuleViolation(f"任務 {t} 不是{from_stage}的任務。")
        if next(x for x in cand["tasks"] if x["id"] == t)["carried"]:
            raise RuleViolation(f"任務 {t} 已經延續過了。")
    if not goal_ids and not task_ids:
        raise RuleViolation("請至少選一個目標或任務。")
    goal_map, unmapped = {}, []
    if goal_ids:
        if goals_base is None:
            raise RuleViolation("延續目標要附上新階段目標的版本（goals_base）。")
        before = {g["id"] for g in db.list_goals(pid, to_stage)}
        keep = [dict(g) for g in db.list_goals(pid, to_stage)]
        new = [{"item": src_goals[g]["item"], "criteria": src_goals[g]["criteria"], "source": "期中計畫",
                "basis": f"延續自{from_stage}目標 {g}"} for g in goal_ids]
        plans.edit_goals(pid, to_stage, keep + new, goals_base, by=by)
        added = sorted(g["id"] for g in db.list_goals(pid, to_stage) if g["id"] not in before)
        if len(added) != len(goal_ids):
            raise RuleViolation("延續的目標數量對不上，為了不弄錯來源先停止。")
        goal_map = dict(zip(goal_ids, added))
    task_map = {}
    if task_ids:
        if tasks_base is None:
            raise RuleViolation("延續任務要附上新階段任務的版本（tasks_base）。")
        before = {t["id"] for t in db.list_tasks(pid, to_stage)}
        keep = [dict(t) for t in db.list_tasks(pid, to_stage)]
        src_code = {f"G{i}": g["id"] for i, g in enumerate(db.list_goals(pid, from_stage), 1)}
        tgt_code = {g["id"]: f"G{i}" for i, g in enumerate(db.list_goals(pid, to_stage), 1)}
        new = []
        for t in task_ids:
            s = src_tasks[t]
            refs = []
            for ref in db.split_refs(s["goal_refs"] or ""):  # 任務用目標代號（G1、G2…，依順序）對應目標
                gid = src_code.get(ref)
                if gid in goal_map:
                    refs.append(tgt_code[goal_map[gid]])
                else:
                    unmapped.append({"task_id": t, "goal_ref": ref})
            new.append({k: s[k] for k in ("name", "task_type", "line", "phase", "description", "criteria", "deliverable",
                                          "assignee", "workload", "workload_basis") if k in s}
                       | {"goal_refs": db.SEP.join(refs), "due_date": None})
        plans.edit_tasks(pid, to_stage, keep + new, tasks_base, by=by)
        added = sorted(t["id"] for t in db.list_tasks(pid, to_stage) if t["id"] not in before)
        if len(added) != len(task_ids):
            raise RuleViolation("延續的任務數量對不上，為了不弄錯來源先停止。")
        task_map = dict(zip(task_ids, added))
    with transaction() as c:
        for kind, m in (("目標", goal_map), ("任務", task_map)):
            for old, new_id in m.items():
                c.execute("INSERT INTO stage_links (project_id, from_stage, to_stage, kind, from_id, to_id, mode, note, created_by, created_at)"
                          " VALUES (?,?,?,?,?,?,'延續',?,?,?)", (pid, from_stage, to_stage, kind, old, new_id, note or None, by, db.now()))
    db.log(pid, by, "跨階段延續", basis=f"{from_stage} → {to_stage}", result=f"目標 {len(goal_map)} 項、任務 {len(task_map)} 項", stage=to_stage)
    return {"goals": goal_map, "tasks": task_map, "unmapped_goal_refs": unmapped,
            "note": "延續的目標與任務在新階段是待確認，請照一般流程確認目標與分工。截止日沒有延續，請重新設定。"}


def links(pid):
    return [dict(r) for r in db.query("SELECT * FROM stage_links WHERE project_id=? ORDER BY id", (pid,))]
