"""分工用的一般程式：截止日、目標涵蓋檢查、分籤、分工表與任務包。這些都不呼叫模型，不花額度。"""
import json
from datetime import date, timedelta

import db
import rulebook as rb

LEADER_DUTIES = ["題目規劃", "確認與調整任務包", "成果整合與檢查"]  # 期中計畫：組長的工作也列在分工表上
CODE_TYPES = ("數據分析", "模型訓練", "系統開發")


# ---------- 預留審核天數 ----------
def buffer_status(stage_row, today=None, group=True):
    """回傳截止日相關的資訊。組員可用的天數比預留給組長的天數還少時，need_decision 為 True。
    個人專題沒有組員要等，不預留天數，任務排到截止日。"""
    today = today or date.today()
    deadline = stage_row["deadline"]
    buffer = (stage_row["buffer_days"] if stage_row["buffer_days"] is not None else 7) if group else 0
    if not deadline:
        return {"deadline": None, "buffer": buffer}
    dl = date.fromisoformat(deadline)
    days_left = (dl - today).days
    member_days = days_left - buffer
    return {
        "deadline": dl,
        "buffer": buffer,
        "days_left": days_left,
        "member_days": member_days,
        "member_due": dl - timedelta(days=buffer),
        "suggest": max(days_left // 2, 0),
        "need_decision": group and days_left > 0 and member_days < buffer and not stage_row["buffer_note"],
    }


def load_list(stage_row, field):
    """讀取階段或負責線清單（JSON）。"""
    try:
        return json.loads(stage_row[field] or "[]")
    except (json.JSONDecodeError, KeyError, IndexError):
        return []


def phase_weights(tasks, phases):
    """每個階段需要的時間，用「最忙的那條線」在該階段的工作量估算，因為各條線同時進行。"""
    out = {}
    for ph in phases:
        per_line = {}
        for t in tasks:
            if t["phase"] == ph["name"]:
                per_line[t["line"]] = per_line.get(t["line"], 0) + (t["workload"] or 2)
        out[ph["name"]] = max(per_line.values(), default=1)
    return out


def phase_dues(tasks, phases, member_due, today=None):
    """依各階段的工作量比例，把今天到組員截止日之間的天數分給各階段。回傳 ({階段: 日期}, 提醒)。"""
    today = today or date.today()
    w = phase_weights(tasks, phases)
    total_w = sum(w.values()) or 1
    days = max((member_due - today).days, 0)
    dues, acc = {}, 0
    for ph in phases:
        acc += w[ph["name"]]
        dues[ph["name"]] = today + timedelta(days=round(days * acc / total_w))
    msg = ""
    if phases and (dues[phases[0]["name"]] - today).days <= 3:
        msg = f"第一階段「{phases[0]['name']}」只有 {(dues[phases[0]['name']] - today).days} 天，時間很趕，可以考慮調整階段或手動改截止日。"
    return dues, msg


def line_summary(tasks, lines, phases):
    """回傳 [(線, 說明, 總分, {階段: [任務]})]，用來畫「線 × 階段」的總覽。"""
    out = []
    for ln in lines:
        mine = [t for t in tasks if t["line"] == ln["name"]]
        grid = {ph["name"]: [t for t in mine if t["phase"] == ph["name"]] for ph in phases}
        out.append((ln["name"], ln.get("desc", ""), sum(t["workload"] or 2 for t in mine), grid))
    return out


# ---------- 目標涵蓋檢查 ----------
def goal_codes(goals):
    return {f"G{i}": g for i, g in enumerate(goals, 1)}


def coverage(goals, tasks, notes):
    """回傳沒有任何任務負責、也沒有標記「不需要獨立任務」的目標編號。"""
    covered = set()
    for t in tasks:
        covered.update(db.split_refs(t["goal_refs"]))
    return [c for c in goal_codes(goals) if c not in covered and c not in notes]


def load_notes(stage_row):
    try:
        return json.loads(stage_row["coverage_notes"] or "{}")
    except json.JSONDecodeError:
        return {}


# ---------- 分工表 ----------
def short(t):
    return f"{t['code']} {t['name']}（{db.WORKLOAD_NAME.get(t['workload'], '輕')}）"


def fmt_date(d):
    if not d:
        return "未定"
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d.month}/{d.day}"


def people_tasks(pid, tasks):
    """依負責人整理任務。共同負責的任務會出現在每位負責人底下。回傳 {姓名: [任務]}，組長排第一。"""
    leader = db.leader_name(pid)
    names = [leader] + db.member_names(pid)
    out = {n: [] for n in names}
    for t in tasks:
        for n in db.split_refs(t["assignee"]):
            out.setdefault(n, []).append(t)
    return out


def division_text(p, stage, pid, tasks, kind, phases):
    lines = [f"【{p['course']}　{stage}分工】"]
    topic = db.stage_topic(pid, stage)["topic"]
    if topic:
        lines.append(f"題目：{topic}")
    if phases:
        lines.append("階段：" + " → ".join(f"{ph['name']}（{fmt_date(ph.get('due'))} 前）" for ph in phases))
    leader = db.leader_name(pid)
    order = {ph["name"]: i for i, ph in enumerate(phases)}
    for name, ts in people_tasks(pid, tasks).items():
        owned = "、".join(dict.fromkeys(t["line"] for t in ts if t["line"]))
        head = f"組長 {name}" if (name == leader and kind == "小組") else name
        lines.append(f"\n{head}" + (f"｜{owned}" if owned else "") + "：")
        if name == leader and kind == "小組":
            lines.append("・" + "、".join(LEADER_DUTIES))
        for t in sorted(ts, key=lambda x: order.get(x["phase"], 99)):
            lines.append(f"・[{t['phase']}] {t['name']}（{db.WORKLOAD_NAME.get(t['workload'], '中')}）")
        if not ts and not (name == leader and kind == "小組"):
            lines.append("・（尚未分配）")
    unassigned = [t for t in tasks if not t["assignee"]]
    if unassigned:
        lines.append("\n尚未分配：" + "、".join(short(t) for t in unassigned))
    return "\n".join(lines)


# ---------- 任務包 ----------
def package_md(p, stage, pid, name, my_tasks, all_tasks, goals, docs, phases=()):
    gmap = goal_codes(goals)
    by_code = {t["code"]: t for t in all_tasks}
    order = {ph["name"]: i for i, ph in enumerate(phases)}
    my_tasks = sorted(my_tasks, key=lambda x: order.get(x["phase"], 99))
    owned = "、".join(dict.fromkeys(t["line"] for t in my_tasks if t["line"]))
    title = f"{p['course']}／{db.stage_topic(pid, stage)['topic'] or '題目未定'}"
    due = min((t["due_date"] for t in my_tasks if t["due_date"]), default=None)
    out = [
        f"# 任務包：{name}",
        "",
        f"- 專題：{title}（{stage}）",
        f"- 你負責的線：{owned or '（未指定）'}，共 {len(my_tasks)} 個任務，最早的截止日是 {fmt_date(due)}",
        f"- 完成後交給組長 {db.leader_name(pid)}",
    ]
    if p["submit_folder"] and owned:
        out.append(f"- 完成後把檔案放進共用交件資料夾裡，你負責的線的子資料夾（{owned}），系統會自動收件並檢查。"
                   "改過再放一次即可，會自動記成新版本")
    if p["ai_policy"]:
        out.append(f"- 這門課的 AI 使用規範：{p['ai_policy']}")
    if phases:
        out += ["", "## 全組的階段", ""]
        out += [f"{i}. {ph['name']}（{fmt_date(ph.get('due'))} 前）：{ph.get('desc', '')}" for i, ph in enumerate(phases, 1)]
        out += ["", "同一階段大家同時進行，全組完成後才進入下一階段。"]
    for t in my_tasks:
        out += ["", f"## [{t['phase'] or '未分階段'}] {t['code']} {t['name']}", "",
                f"工作量：{db.WORKLOAD_NAME.get(t['workload'], '輕')}　類型：{t['task_type'] or '其他'}　截止日：{fmt_date(t['due_date'])}",
                "", "### 要做什麼", "", t["description"] or "（無）"]
        refs = [r for r in db.split_refs(t["goal_refs"]) if r in gmap]
        if refs:
            out += ["", "### 這個任務負責的目標", ""]
            for r in refs:
                g = gmap[r]
                out.append(f"- {r} {g['item']}：{g['criteria'] or ''}")
        crit = [c.strip("-・ ") for c in (t["criteria"] or "").splitlines() if c.strip()]
        out += ["", "### 完成標準（繳交前請自己逐項對照）", ""] + [f"- [ ] {c}" for c in crit or ["（無）"]]
        out += ["", "### 交付格式", "", t["deliverable"] or "（請向組長確認）"]
        wrules, _ = rb.applicable(pid, rb.form_of_task(t["task_type"]), "寫作")
        if wrules:
            out += ["", "### 寫作規則（組長確認過，審核時也會檢查）", ""]
            out += [f"- {r['content']}" + (f"（例：「{r['example'][:40]}」）" if r.get("example") else "") for r in wrules]
        deps = [by_code[d] for d in db.split_refs(t["depends_on"]) if d in by_code]
        if deps:
            out += ["", "### 要等這些任務先完成", ""]
            out += [f"- {d['code']} {d['name']}：{d['assignee'] or '尚未分配'}負責，預計 {fmt_date(d['due_date'])} 完成" for d in deps]
        if t["ai_prompt"]:
            out += ["", "### 可以直接交給 AI 的提示", "",
                    "整段複製貼給你使用的 AI。AI 產出的內容仍要自己看過，並對照上面的完成標準。", "",
                    "```text", t["ai_prompt"].strip()
                    + ("\n\n寫作時請遵守：\n" + "\n".join(f"- {r['content']}" for r in wrules) if wrules else ""), "```"]
        if t["code_template"]:
            out += ["", "### 程式碼範本與執行說明", "", t["code_template"].strip()]
    if docs:
        out += ["", "## 參考文件", "", "以下是老師提供的文件，可以向組長索取："]
        out += [f"- {d['filename']}（{d['doc_type']}）" for d in docs]
    out += ["", "## 遇到問題時", "",
            "- 看不懂要做什麼，或覺得完成標準做不到，請直接私訊組長，說明卡在哪一步。",
            "- 引用的文獻和數據要能查到出處，不確定的地方請標註出來，不要自己補。"]
    return "\n".join(out) + "\n"


def formal_progress(pid, stage):
    """正式進度（P = 100% × Σ b_i c_i / Σ b_i）。計算在 core/progress.py，這裡只是給舊程式呼叫的入口。"""
    from core import progress
    return progress.formal_progress(pid, stage)
