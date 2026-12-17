"""主控 Agent：理解目標、規劃分工，並產生程式範本。"""
import json

import db
from core import roles
from core import gate
import skills
import llm
from llm import LLMError, generate_json, main_model

MAX_SECTION_CHARS = 80000  # 每一段文件的上限，避免一次用掉太多額度。超過時畫面會提醒，不會默默截掉

# SYSTEM_GOALS 的內容已搬到 skills/ 資料夾的 SKILL.md，執行時才載入


def _join(docs):
    from core import provenance
    for d in docs:
        if (d["text"] or "").strip():
            provenance.read(f"document:{d['id']}")  # 新核心呼叫時，用到的文件就是宣告的資料來源
    def head(d):
        types = db.doc_types(d)
        # 標出來源與日期，審核 Agent 才能比對口頭說明和學習平台的說法有沒有不同
        info = [f"內含：{'、'.join(types)}"] if len(types) > 1 else []
        info.append(f"來源：{d['source'] or '上傳'}，加入日期：{(d['uploaded_at'] or '')[:10]}")
        return f"《{d['filename']}》（{'，'.join(info)}）"
    text = "\n\n".join(f"{head(d)}\n{d['text'] or ''}" for d in docs)
    return text[:MAX_SECTION_CHARS]


def topic_block(pid, stage):
    """題目、題目說明與組長確認題目時已知的風險。"""
    t = db.stage_topic(pid, stage)
    out = f"【專題題目】{t['topic'] or '尚未決定'}"
    if t["note"]:
        out += f"\n【題目說明（組長定的範圍與切入角度，請照這個範圍規劃）】\n{t['note']}"
    if t["risks"]:
        out += "\n【組長確認題目時已知的風險】\n" + "\n".join(f"- {r}" for r in t["risks"])
    return out


NO_FEEDBACK = "（目前沒有期中的老師回饋。請在「不確定的地方」提醒組長確認老師是否給過回饋，不要自行猜測老師的意見）"


def collect_materials(pid, stage):
    """整理設定目標要讀的資料。期末會一併讀取期中的成果、老師回饋與期中目標。"""
    cur = db.list_documents(pid, stage)
    m = {
        # 含評分標準的文件只放在評分標準段落，不重複送出，節省額度
        "requirements": _join([d for d in cur if db.has_type(d, "作業要求", "範本") and not db.has_type(d, "評分標準", "名單")]),
        # 「其他」是補充資料（課程頁文字、行程），「討論資料」是組長和 AI 或組員討論出來的底稿，都另外列出。
        # 討論資料裡老師的要求，組長確認後會另存成作業要求。「名單」有同學的學號姓名，不送給模型
        "others": _join([d for d in cur if set(db.doc_types(d)) <= {"其他", "討論資料"}]),
        "rubric": _join([d for d in cur if db.has_type(d, "評分標準")]),
        "rubric_note": "",
        "mid_output": "",
        "mid_feedback": "",
        "mid_goals": "",
    }
    m["continues"] = bool(db.get_project(pid)["continues"] if db.get_project(pid)["continues"] is not None else 1)
    if stage == "期末":
        mid = db.list_documents(pid, "期中")
        if not m["rubric"]:
            mid_rubric = _join([d for d in mid if db.has_type(d, "評分標準")])
            if mid_rubric:
                m["rubric"], m["rubric_note"] = mid_rubric, "（期末未提供，沿用期中評分標準）"
        m["mid_feedback"] = _join([d for d in mid if db.has_type(d, "老師回饋")])
        if m["continues"]:  # 期中、期末是不同題目時，期中的成果與目標不能當成期末的依據
            m["mid_output"] = _join([d for d in mid if db.has_type(d, "成果文件")])
            mid_goals = [g for g in db.list_goals(pid, "期中") if g["status"] == "已確認"]
            m["mid_goals"] = "\n".join(f"- {g['item']}：{g['criteria']}" for g in mid_goals)
    names = {"requirements": "作業要求與範本", "rubric": "評分標準", "mid_output": "期中成果", "mid_feedback": "老師回饋"}
    m["truncated"] = [names[k] for k in names if len(m[k]) >= MAX_SECTION_CHARS]
    return m


def set_goals(pid, stage, feedback=""):
    """產生某個階段的目標清單。feedback 是組長對上一版理解的修正意見。"""
    project = db.get_project(pid)
    m = collect_materials(pid, stage)
    if not m["requirements"] and not m["rubric"]:
        raise LLMError(f"{stage}還沒有上傳作業要求或評分標準。")

    prompt = f"""【課程】{project['course']}　【個人或小組】{project['kind']}　【目前階段】{stage}
{topic_block(pid, stage)}

【本階段的作業要求與範本】
{m['requirements'] or '（無）'}

【評分標準（文件可能同時包含作業要求與範本）】{m['rubric_note']}
{m['rubric'] or '（無）'}
"""
    if m.get("others"):
        prompt += f"""
【其他補充資料（課程頁文字、行程、組員或 AI 討論出來的研究底稿等，不是作業要求本身。只用來理解範圍，裡面組員自己規劃的研究方法、比較對象、分工都不是老師的要求，不可以列成目標）】
{m['others']}
"""
    if stage == "期末" and m["continues"]:
        prompt += f"""
【期中成果（期中計畫書等）】
{m['mid_output'] or '（無）'}

【老師對期中的回饋】
{m['mid_feedback'] or NO_FEEDBACK}

【期中已確認的目標】
{m['mid_goals'] or '（無）'}
"""
    elif stage == "期末":
        prompt += f"""
【老師對期中報告的回饋】
注意：這門課期中、期末是不同題目的獨立報告。期中的題目內容與期末無關，
只能參考回饋裡和題目無關的通用建議（例如報告方式、時間掌控、投影片格式、引用來源），不要把期中題目的內容當成期末目標。
{m['mid_feedback'] or NO_FEEDBACK}
"""
    if stage == "期末":
        # 期中、期末是不是同一個題目，由組長設定。Agent 比對後如果覺得不一致，只提醒，不自己改做法
        mid_out = m["mid_output"] or _join([d for d in db.list_documents(pid, "期中") if db.has_type(d, "成果文件")])
        if mid_out:
            if not m["continues"]:
                prompt += f"\n【期中成果開頭（只用來判斷題目是否相同，不要當成期末目標的依據）】\n{mid_out[:1200]}\n"
            prompt += (f"\n【組長的設定】{'期末延續期中的題目' if m['continues'] else '期中、期末是不同題目的獨立報告'}。"
                       "請比對期中成果和期末的要求與題目，如果看起來和組長的設定不一致，"
                       "在「不確定的地方」寫出來，請組長到專題設定「基本資料」的「期中和期末的關係」確認，不要自己改變做法。\n")
    if feedback:
        prompt += f"\n【組長對上一版理解的修正意見，請依此調整】\n{feedback}\n"

    system, skill = skills.system_for("goal-setting", project_id=pid)
    print(f"目標設定：" + ("（模擬模式，不會送出）準備" if gate.is_mock() else "") + f"送出約 {len(prompt) + len(system)} 字給模型"
          f"（作業要求 {len(m['requirements'])}、評分標準 {len(m['rubric'])}、期中成果 {len(m['mid_output'])}、"
          f"老師回饋 {len(m['mid_feedback'])}）")
    result = gate.call_json("產生目標", prompt, model=main_model(), system=system, project_id=pid, task="set_goals")

    # 來源只能是確實有提供的資料，避免冒充老師的標準或回饋
    allowed = {"Agent建議", "組長新增"}
    if m["requirements"]:
        allowed.add("老師要求")
    if "討論資料" in (m.get("others") or ""):
        allowed.add("本組規劃")
    if m["rubric"]:
        allowed.add("老師評分標準")
    if m["mid_feedback"]:
        allowed.add("老師回饋")
    if m["mid_output"] or m["mid_goals"]:
        allowed.add("期中計畫")
    goals = []
    for g in result.get("目標", []):
        src = g.get("來源", "")
        goals.append(
            {
                "item": g.get("項目", ""),
                "criteria": g.get("驗收標準", ""),
                "source": src if src in allowed else "Agent建議",
                "basis": g.get("依據", ""),
            }
        )
    goals = [g for g in goals if g["item"].strip()]
    if not goals:
        raise LLMError("模型沒有產生任何目標，請確認上傳的文件內容是否正確。")

    db.replace_goals(pid, stage, goals, "待確認", by="主控Agent")
    # 待確認問題：每題附 2 到 3 個選項，組長點一下就能回答。舊格式（只有問句）也接受
    questions = []
    for q in result.get("待確認問題", []) or []:
        if isinstance(q, dict) and str(q.get("問題", "")).strip():
            questions.append((str(q["問題"]).strip().replace("\n", " "), [str(o).strip() for o in q.get("選項") or [] if str(o).strip()][:3]))
        elif isinstance(q, str) and q.strip():
            questions.append((q.strip().replace("\n", " "), []))
    db.set_meta(f"goal_qopts:{pid}:{stage}", json.dumps(dict(questions), ensure_ascii=False))
    db.set_meta(f"goal_qa:{pid}:{stage}", "{}")
    db.update_stage(
        pid, stage, goal_summary=result.get("理解摘要", ""),
        goal_questions="\n".join(q for q, _ in questions), goals_confirmed_at=None,
        goal_check=None, goal_check_at=None,  # 目標換了，舊的檢查結果不再適用
    )
    used = [k for k, v in (("評分標準" + m["rubric_note"], m["rubric"]), ("老師回饋", m["mid_feedback"]),
                           ("期中成果", m["mid_output"])) if v]
    db.log(
        pid,
        "主控Agent",
        "產生目標清單" + ("（依組長回饋重新產生）" if feedback else ""),
        basis=f"Skill：{skill}，" + ("、".join(used) or "作業要求（無評分標準）"),
        result=f"{len(goals)} 項目標，待組長確認（模型：{llm.last_model}）",
        stage=stage,
    )
    return goals


# ---------- 拆分任務 ----------
TASK_TYPES = ["文件撰寫", "簡報製作", "數據分析", "模型訓練", "系統開發", "文獻整理", "其他"]
DISC_CHARS = 12000  # 拆任務時附上的討論資料上限，分工通常寫在前段
REQ_CHARS = 15000  # 拆任務時附上的作業要求上限，目標清單已經整理過重點，這裡只需要格式等細節

# SYSTEM_TASKS 的內容已搬到 skills/ 資料夾的 SKILL.md，執行時才載入
def task_context(pid, stage):
    """拆任務與產生程式範本共用的背景資料。"""
    project = db.get_project(pid)
    info = db.get_stage(pid, stage)
    goals = [g for g in db.list_goals(pid, stage) if g["status"] == "已確認"]
    gtext = "\n".join(f"G{i}【{g['source']}】{g['item']}：{g['criteria'] or ''}" for i, g in enumerate(goals, 1))
    head = (f"【課程】{project['course']}　【個人或小組】{project['kind']}　【目前階段】{stage}\n"
            f"{topic_block(pid, stage)}\n"
            f"【課程的 AI 使用規範】{project['ai_policy'] or '（未提供）'}\n\n"
            f"【組長確認過的理解】\n{info['goal_summary'] or '（無）'}\n\n【已確認的目標】\n{gtext}\n")
    return project, goals, head


def split_tasks(pid, stage, feedback=""):
    """把已確認的目標拆成任務。回傳整理好的任務清單（尚未存檔，由畫面決定是否儲存）。"""
    project, goals, head = task_context(pid, stage)
    if not goals:
        raise LLMError("這個階段還沒有已確認的目標。")
    m = collect_materials(pid, stage)
    req = (m["requirements"] + "\n\n" + m["rubric"]).strip()[:REQ_CHARS]
    people = len(db.member_names(pid))
    prompt = head + (
        f"\n【總人數（含組長）】{people + 1}，所以要規劃 {people + 1} 條負責線\n" if project["kind"] == "小組"
        else "\n【個人專題，所有任務都由組長自己完成，只要一條負責線】\n"
    ) + f"\n【作業要求與評分標準（節錄，供格式要求參考）】\n{req or '（無）'}\n"
    # 組員還有幾天：決定要切幾個階段
    import planning as pl
    bs = pl.buffer_status(db.get_stage(pid, stage), group=project["kind"] == "小組")
    if bs.get("deadline"):
        if project["kind"] == "小組":
            prompt += (f"\n【時間】今天到組員的完成日（{pl.fmt_date(bs['member_due'])}）還有 {max(bs['member_days'], 0)} 天，"
                       f"之後 {bs['buffer']} 天是組長審核與整合\n")
        else:
            prompt += f"\n【時間】今天到截止日（{pl.fmt_date(bs['deadline'])}）還有 {max(bs['days_left'], 0)} 天\n"
    # 組長自己整理的討論資料：裡面寫了分工就照著走
    disc = [d for d in db.list_documents(pid, stage) if db.has_type(d, "討論資料") and (d["text"] or "").strip()]
    if disc:
        room, parts = DISC_CHARS, []
        from core import provenance
        for d in disc:
            t = d["text"].strip()[:room]
            provenance.read(f"document:{d['id']}")
            parts.append(f"《{d['filename']}》\n{t}")
            room -= len(t)
            if room <= 0:
                break
        prompt += "\n【組長提供的討論資料（可能寫了本組已經決定的分工）】\n" + "\n\n".join(parts) + "\n"
    if feedback:
        prompt += f"\n【組長對上一版拆分的意見，請依此調整】\n{feedback}\n"
    system, skill = skills.system_for("task-planning", project_id=pid)
    print(f"規劃分工：" + ("（模擬模式，不會送出）準備" if gate.is_mock() else "") + f"送出約 {len(prompt) + len(system)} 字給模型")
    import os
    grouped = os.getenv("TEAMLEAD_UAT") == "Ollama" and len(goals) <= 8
    if grouped:
        prompt += ("\n本次格式改為依目標編號分組的 JSON，每個 G 編號對應一個任務陣列。"
                   "每組優先只列一件可交付的任務，名稱須各異，不得重複，完成標準需可核對。"
                   f"\n目標分組數={len(goals)}")
    result = gate.call_json("規劃分工", prompt, model=main_model(), system=system, project_id=pid, task="split_tasks")

    if grouped and "任務" not in result:
        result["任務"] = [dict(row, 對應目標=[key])
                         for key in (f"G{i+1}" for i in range(len(goals)))
                         for row in result.get(key, []) if isinstance(row, dict)]
    phases = [{"name": str(x.get("名稱", "")).strip(), "desc": str(x.get("說明", ""))}
              for x in result.get("階段", []) if str(x.get("名稱", "")).strip()]
    lines = [{"name": str(x.get("名稱", "")).strip(), "desc": str(x.get("說明", ""))}
             for x in result.get("負責線", []) if str(x.get("名稱", "")).strip()]
    raw = [t for t in result.get("任務", []) if str(t.get("名稱", "")).strip()]
    if grouped:
        unique=[]
        for row in raw:
            if row not in unique:
                unique.append(row)
        raw=unique
    if not raw:
        raise LLMError("模型沒有產生任何任務，請再試一次。")
    # 模型提到但沒列出的階段或線，補進清單，避免任務對不到
    for t in raw:
        ph, ln = str(t.get("階段", "")).strip() or "未分階段", str(t.get("負責線", "")).strip() or "未分線"
        if ph not in [x["name"] for x in phases]:
            phases.append({"name": ph, "desc": ""})
        if ln not in [x["name"] for x in lines]:
            lines.append({"name": ln, "desc": ""})
    order = {x["name"]: i for i, x in enumerate(phases)}
    raw.sort(key=lambda t: (order.get(str(t.get("階段", "")).strip() or "未分階段", 99)))
    valid_goals = {f"G{i}" for i in range(1, len(goals) + 1)}
    tasks = []
    for i, t in enumerate(raw, 1):
        refs = [g for g in _as_list(t.get("對應目標")) if g in valid_goals]
        typ = t.get("類型") if t.get("類型") in TASK_TYPES else "其他"
        tasks.append({
            "code": f"T{i}",
            "name": str(t["名稱"]).strip(),
            "task_type": typ,
            "line": str(t.get("負責線", "")).strip() or "未分線",
            "phase": str(t.get("階段", "")).strip() or "未分階段",
            "goal_refs": db.SEP.join(dict.fromkeys(refs)),
            "description": str(t.get("要做什麼", "")),
            "criteria": "\n".join(str(c) for c in _as_list(t.get("完成標準"))),
            "deliverable": str(t.get("交付格式", "")),
            "workload": db.WORKLOAD.get(t.get("工作量"), 2),
            "ai_prompt": str(t.get("給AI的提示", "")),
        })
    db.update_stage(pid, stage, split_note=str(result.get("拆分說明", "")),
                    phases=json.dumps(phases, ensure_ascii=False), lines=json.dumps(lines, ensure_ascii=False))
    db.log(pid, "主控Agent", "規劃分階段分工" + ("（依組長意見重新規劃）" if feedback else ""),
           basis=f"Skill：{skill}，{len(goals)} 項已確認目標" + (f"，討論資料 {len(disc)} 份（有寫分工就照著走）" if disc else ""),
           result=f"{len(phases)} 個階段、{len(lines)} 條負責線、{len(tasks)} 個任務，待組長確認（模型：{llm.last_model}）", stage=stage)
    return tasks


def _as_list(v):
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return db.split_refs(str(v or ""))


# SYSTEM_CODE 的內容已搬到 skills/ 資料夾的 SKILL.md，執行時才載入
def code_template(pid, stage, task):
    """為單一程式類任務產生程式碼範本與執行說明。"""
    _, _, head = task_context(pid, stage)
    prompt = head + (
        f"\n【任務】{task['code']} {task['name']}（{task['task_type']}）\n"
        f"【要做什麼】\n{task['description']}\n【完成標準】\n{task['criteria']}\n【交付格式】{task['deliverable']}\n"
    )
    system, skill = skills.system_for("code-template", project_id=pid, form="程式")
    text = gate.call_text("程式範本", prompt, model=main_model(), system=system, project_id=pid, task="code_template")
    db.log(pid, roles.MAKE, "產生程式範本", basis=f"Skill：{skill}", result=f"{task['code']} {task['name']}（模型：{llm.last_model}）", stage=stage)
    return text.strip()
