"""共同版與個人版任務包（D4 下半，M2-5）與抽籤服務（舊版邏輯移植）。

任務包：
- 共同內容只存一份：專題與題目、確認過的目標、全組階段、課程要求的文件名稱、全部任務的一覽（代號、名稱、負責人、截止日）、共同寫作規則
- 個人版只存自己的部分：自己的任務（要做什麼、完成標準、交付格式、工作量與依據）、方法（AI 使用規範與任務的提示）、
  資源（相關的課程文件）、依賴（自己的任務依賴誰的哪個任務、誰依賴自己）、責任（共同負責的任務標出其他負責人）
- 每次產生是一個新版本（不能修改），basis_hash 記下產生時目標、任務、規則的內容，之後內容改了就標「已過時」
- 還有任務沒有負責人、或分工還沒確認時不產生正式版本（可以預覽）
- 舊版的單一 Markdown（plans.packages）仍保留給相容使用

抽籤：
- 只抽還沒有負責人的任務，候選人是專題成員（可以指定），用公開的亂數種子，任何人都可以重算結果
- 盡量平均：依工作量由重到輕，每次抽給目前負擔最輕的人之中的一位（同樣輕的用亂數決定）
- 抽籤結果是統一確認（tasks.lottery），核准才寫入分工，寫入前檢查任務在抽籤後沒有被改過
"""
import hashlib
import json
import random
import secrets

import db
import planning as pl
import rulebook as rb
from core import confirmations
from core.tx import RuleViolation, StaleWrite, transaction


def _basis(pid, stage):
    goals = [(g["id"], g["item"], g["criteria"], g["status"]) for g in db.list_goals(pid, stage)]
    tasks = [(t["id"], t["rev"]) for t in db.list_tasks(pid, stage)]
    rules = [(r["id"], r["content"], r["status"]) for r in rb.applicable(pid, None, "寫作")[0]]
    return hashlib.sha256(json.dumps([goals, tasks, rules], ensure_ascii=False, default=str).encode()).hexdigest()[:24]


def _members(pid):
    return {m["name"]: m for m in db.list_members(pid)}


def build(pid, stage):
    """組出共同內容與每位成員的個人內容（不寫入）。回傳 (common, parts{member_id: personal}, problems)。"""
    p = db.get_project(pid)
    if not p:
        raise RuleViolation("找不到這個專題。")
    st = db.get_stage(pid, stage)
    goals = db.list_goals(pid, stage)
    tasks = db.list_tasks(pid, stage)
    members = _members(pid)
    problems = []
    if not tasks:
        problems.append("還沒有任務。")
    unassigned = [t["code"] for t in tasks if not (t["assignee"] or "").strip()]
    if unassigned:
        problems.append("還有任務沒有負責人：" + "、".join(unassigned))
    unknown = sorted({n for t in tasks for n in db.split_refs(t["assignee"] or "") if n not in members})
    if unknown:
        problems.append("負責人不是專題成員：" + "、".join(unknown))
    if st and not st["tasks_confirmed_at"]:
        problems.append("分工還沒有確認。")
    docs = [d for d in db.list_documents(pid, stage) if db.has_type(d, "作業要求", "評分標準", "範本")]
    gcode = {g["id"]: f"G{i}" for i, g in enumerate(goals, 1)}
    common = {
        "project": {"course": p["course"], "topic": db.stage_topic(pid, stage)["topic"], "stage": stage,
                    "deadline": st["deadline"] if st else None, "leader": db.leader_name(pid), "ai_policy": p["ai_policy"]},
        "goals": [{"code": gcode[g["id"]], "item": g["item"], "criteria": g["criteria"], "status": g["status"]} for g in goals],
        "phases": pl.load_list(st, "phases") if st else [],
        "documents": [{"document_id": d["id"], "name": d["filename"], "type": d["doc_type"]} for d in docs],
        "tasks": [{"task_id": t["id"], "code": t["code"], "name": t["name"], "assignee": t["assignee"], "due_date": t["due_date"],
                   "phase": t["phase"]} for t in tasks],
        "rules": [{"rule_id": r["id"], "content": r["content"]} for r in rb.applicable(pid, None, "寫作")[0] if (r["form"] or "全部") == "全部"],
    }
    by_code = {t["code"]: t for t in tasks}
    parts = {}
    for name, m in members.items():
        mine = [t for t in tasks if name in db.split_refs(t["assignee"] or "")]
        if not mine:
            continue
        codes = {t["code"] for t in mine}
        personal = {"member": name, "tasks": [], "methods": [], "resources": [], "dependencies": [], "responsibilities": []}
        for t in mine:
            personal["tasks"].append({"task_id": t["id"], "code": t["code"], "name": t["name"], "description": t["description"],
                                      "criteria": [c.strip("-・ ") for c in (t["criteria"] or "").splitlines() if c.strip()],
                                      "deliverable": t["deliverable"], "due_date": t["due_date"], "workload": t["workload"],
                                      "workload_basis": t["workload_basis"], "goal_refs": list(db.split_refs(t["goal_refs"] or ""))})
            form_rules = [r["content"] for r in rb.applicable(pid, rb.form_of_task(t["task_type"]), "寫作")[0]
                          if (r["form"] or "全部") != "全部"]
            if t["ai_prompt"] or form_rules:
                personal["methods"].append({"code": t["code"], "ai_prompt": t["ai_prompt"], "form_rules": form_rules})
            for dep in db.split_refs(t["depends_on"] or ""):
                if dep in by_code and dep not in codes:
                    personal["dependencies"].append({"code": t["code"], "waits_for": dep, "owner": by_code[dep]["assignee"]})
            others = [n for n in db.split_refs(t["assignee"] or "") if n != name]
            if others:
                personal["responsibilities"].append({"code": t["code"], "shared_with": others})
        for t in tasks:
            if t["code"] not in codes and codes & set(db.split_refs(t["depends_on"] or "")):
                personal["dependencies"].append({"code": t["code"], "depends_on_you": sorted(codes & set(db.split_refs(t["depends_on"] or ""))),
                                                 "owner": t["assignee"]})
        personal["resources"] = [{"document_id": d["id"], "name": d["filename"]} for d in docs]
        parts[m["id"]] = personal
    return common, parts, problems


def preview(pid, stage):
    common, parts, problems = build(pid, stage)
    latest = db.query("SELECT id, version_no, basis_hash, created_at FROM packages WHERE project_id=? AND stage=? ORDER BY version_no DESC LIMIT 1",
                      (pid, stage))
    basis = _basis(pid, stage)
    return {"ready": not problems, "problems": problems, "common": common,
            "parts": [{"member_id": k, **v} for k, v in parts.items()],
            "latest": {**dict(latest[0]), "outdated": latest[0]["basis_hash"] != basis} if latest else None}


def publish(pid, stage, by="組長"):
    """產生一個新的任務包版本。分工沒有確認、還有任務沒有負責人時拒絕。內容和最新版相同時回傳最新版，不重複建立。"""
    common, parts, problems = build(pid, stage)
    if problems:
        raise RuleViolation("還不能產生正式的任務包：" + "".join(problems))
    basis = _basis(pid, stage)
    with transaction() as c:
        last = c.execute("SELECT id, version_no, basis_hash FROM packages WHERE project_id=? AND stage=? ORDER BY version_no DESC LIMIT 1",
                         (pid, stage)).fetchone()
        if last and last["basis_hash"] == basis:
            return {"package_id": last["id"], "version_no": last["version_no"], "unchanged": True}
        no = (last["version_no"] if last else 0) + 1
        pkg = c.execute("INSERT INTO packages (project_id, stage, version_no, common, basis_hash, created_by, created_at) VALUES (?,?,?,?,?,?,?)",
                        (pid, stage, no, json.dumps(common, ensure_ascii=False), basis, by, db.now())).lastrowid
        for mid, personal in parts.items():
            c.execute("INSERT INTO package_parts (package_id, member_id, personal) VALUES (?,?,?)",
                      (pkg, mid, json.dumps(personal, ensure_ascii=False)))
    db.log(pid, by, "產生任務包", basis=stage, result=f"第 {no} 版，{len(parts)} 位成員", stage=stage)
    return {"package_id": pkg, "version_no": no, "unchanged": False}


def get(package_id, member_id=None):
    r = db.query("SELECT * FROM packages WHERE id=?", (package_id,))
    if not r:
        return None
    r = r[0]
    parts = db.query("SELECT member_id, personal FROM package_parts WHERE package_id=?" + (" AND member_id=?" if member_id else "")
                     + " ORDER BY member_id", (package_id, member_id) if member_id else (package_id,))
    if member_id and not parts:
        return None
    return {"package_id": r["id"], "project_id": r["project_id"], "stage": r["stage"], "version_no": r["version_no"],
            "created_at": r["created_at"], "created_by": r["created_by"],
            "outdated": r["basis_hash"] != _basis(r["project_id"], r["stage"]),
            "common": json.loads(r["common"]), "parts": [{"member_id": x["member_id"], **json.loads(x["personal"])} for x in parts],
            "exports": [dict(e) for e in db.query("SELECT id, format, status, created_at FROM exports WHERE scope='任務包'"
                                                  " AND json_extract(target_ids, '$.package_id')=? ORDER BY id", (package_id,))]}


def versions(pid, stage):
    return [dict(r) for r in db.query("SELECT id AS package_id, version_no, created_at, created_by FROM packages WHERE project_id=?"
                                      " AND stage=? ORDER BY version_no DESC", (pid, stage))]


def markdown(pkg, member_id):
    """一位成員的任務包文字（共同內容加上自己的部分），給匯出使用。"""
    c = pkg["common"]
    me = next(x for x in pkg["parts"] if x["member_id"] == member_id)
    out = [f"# 任務包：{me['member']}（第 {pkg['version_no']} 版）", "",
           f"- 專題：{c['project']['course']}／{c['project']['topic'] or '題目未定'}（{c['project']['stage']}）",
           f"- 完成後交給組長 {c['project']['leader']}"]
    if c["project"].get("ai_policy"):
        out.append(f"- 這門課的 AI 使用規範：{c['project']['ai_policy']}")
    out += ["", "## 全組目標", ""] + [f"- {g['code']} {g['item']}：{g['criteria'] or ''}" for g in c["goals"]]
    for t in me["tasks"]:
        out += ["", f"## {t['code']} {t['name']}", "", f"截止日：{t['due_date'] or '未定'}　工作量：{t['workload'] or '未定'}"
                + (f"（依據：{t['workload_basis']}）" if t.get("workload_basis") else ""), "", t["description"] or "（無）", "",
                "### 完成標準", ""] + [f"- [ ] {x}" for x in t["criteria"] or ["（無）"]] + ["", "### 交付格式", "", t["deliverable"] or "（請向組長確認）"]
    if me["dependencies"]:
        out += ["", "## 依賴", ""]
        for d in me["dependencies"]:
            out.append(f"- {d['code']} 要等 {d['waits_for']}（{d['owner']}）" if "waits_for" in d
                       else f"- {d['owner']} 的 {d['code']} 要等你的 {'、'.join(d['depends_on_you'])}")
    if me["responsibilities"]:
        out += ["", "## 共同負責", ""] + [f"- {r['code']} 和 {'、'.join(r['shared_with'])} 一起負責" for r in me["responsibilities"]]
    if c["rules"]:
        out += ["", "## 寫作規則（組長確認過）", ""] + [f"- {r['content']}" for r in c["rules"]]
    if me["resources"]:
        out += ["", "## 參考資料", ""] + [f"- {d['name']}" for d in me["resources"]]
    return "\n".join(out) + "\n"


# ---------- 抽籤 ----------
def draw(pid, stage, task_ids=None, member_ids=None, seed=None, by="組長"):
    """抽籤並建立確認。回傳 {draw_id, confirmation_id, seed, result}。"""
    tasks = {t["id"]: t for t in db.list_tasks(pid, stage)}
    targets = list(dict.fromkeys(task_ids or [t for t in tasks if not (tasks[t]["assignee"] or "").strip()]))
    if not targets:
        raise RuleViolation("沒有要抽籤的任務（只抽還沒有負責人的任務）。")
    for t in targets:
        if t not in tasks:
            raise RuleViolation(f"任務 {t} 不在這個階段。")
        if (tasks[t]["assignee"] or "").strip():
            raise RuleViolation(f"任務 {tasks[t]['code']} 已經有負責人，不參加抽籤。")
    members = {m["id"]: m for m in db.list_members(pid) if m["role"] != "組長"} or {m["id"]: m for m in db.list_members(pid)}
    cands = list(dict.fromkeys(member_ids or sorted(members)))
    if not cands:
        raise RuleViolation("沒有可以抽籤的成員。")
    for m in cands:
        if m not in members:
            raise RuleViolation(f"成員 {m} 不是這個專題的成員。")
    seed = seed or secrets.token_hex(8)
    result = assign(seed, [(t, tasks[t]["workload"] or 1) for t in targets], cands, _current_load(tasks, members))
    base = {str(t): tasks[t]["rev"] for t in targets}
    with transaction() as c:
        did = c.execute("INSERT INTO lottery_draws (project_id, stage, task_ids, candidates, seed, result, created_by, created_at)"
                        " VALUES (?,?,?,?,?,?,?,?)", (pid, stage, json.dumps(targets), json.dumps(cands), seed,
                                                      json.dumps({str(k): v for k, v in result.items()}), by, db.now())).lastrowid
    names = {m: members[m]["name"] for m in cands}
    cid = confirmations.request("tasks.lottery", f"套用抽籤結果（{len(targets)} 個任務）",
                                {"project_id": pid, "stage": stage, "draw_id": did, "base": base},
                                project_id=pid, source_entry="任務頁",
                                impact=[f"{tasks[t]['code']} {tasks[t]['name']} → {names[m]}" for t, m in result.items()])
    with transaction() as c:
        c.execute("UPDATE lottery_draws SET confirmation_id=? WHERE id=?", (cid, did))
    return {"draw_id": did, "confirmation_id": cid, "seed": seed,
            "result": [{"task_id": t, "code": tasks[t]["code"], "member_id": m, "member": names[m]} for t, m in result.items()]}


def _current_load(tasks, members):
    load = {m: 0 for m in members}
    by_name = {members[m]["name"]: m for m in members}
    for t in tasks.values():
        for n in db.split_refs(t["assignee"] or ""):
            if n in by_name:
                load[by_name[n]] += t["workload"] or 1
    return load


def assign(seed, items, candidates, load=None):
    """可以重算的分配：同一個種子、同樣的任務與候選人，結果一定相同。"""
    rng = random.Random(seed)
    load = {m: (load or {}).get(m, 0) for m in candidates}
    out = {}
    for t, w in sorted(items, key=lambda x: (-x[1], x[0])):
        low = min(load.values())
        pick = rng.choice(sorted(m for m in candidates if load[m] == low))
        out[t] = pick
        load[pick] += w
    return out


def _lottery_check(p):
    for t, rev in p["base"].items():
        r = db.query("SELECT rev, assignee, removed_at FROM tasks WHERE id=?", (int(t),))
        if not r or r[0]["rev"] != rev or r[0]["removed_at"] or (r[0]["assignee"] or "").strip():
            raise StaleWrite("抽籤之後任務已經被修改或已經有負責人，請重新抽籤。")


def _lottery_exec(p, by):
    d = db.query("SELECT * FROM lottery_draws WHERE id=?", (p["draw_id"],))[0]
    result = {int(k): v for k, v in json.loads(d["result"]).items()}
    names = {m["id"]: m["name"] for m in db.list_members(p["project_id"])}
    tasks = [dict(t) for t in db.list_tasks(p["project_id"], p["stage"])]
    for t in tasks:
        if t["id"] in result:
            t["assignee"] = names[result[t["id"]]]
            t["lot"] = f"抽籤 {d['id']}"
    from core import plans
    plans.edit_tasks(p["project_id"], p["stage"], tasks, db.snapshot("tasks", p["project_id"], p["stage"]), by=by)
    db.log(p["project_id"], by, "套用抽籤結果", basis=f"抽籤 {d['id']}（種子 {d['seed']}）", result=f"{len(result)} 個任務", stage=p["stage"])
    return {"draw_id": d["id"], "assigned": len(result)}


confirmations.register("tasks.lottery", label="套用抽籤結果", check=_lottery_check, execute=_lottery_exec,
                       done=lambda p, r: all((x["assignee"] or "").strip() for x in db.list_tasks(p["project_id"], p["stage"])
                                             if str(x["id"]) in p["base"]),
                       alternatives=["重新抽籤（會產生新的確認）", "直接在分工表指定負責人"])
