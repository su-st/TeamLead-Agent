"""審核 Agent：使用和主控 Agent 不同的模型，檢查主控 Agent 的產出。
目前負責「目標檢查」，之後擴充到檢查組員的成果。"""
import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import db
from core import gate
import rulebook as rb
import skills
import llm
from agents.main_agent import collect_materials
from llm import LLMError, generate_json, review_model

# gemma 免費版每分鐘能處理的字數比較少，送出的內容控制在 3 萬字內。Gemini 可以讀完整份文件
def review_budget():
    return 30000 if review_model().startswith("gemma") else 150000

# SYSTEM_CHECK_GOALS 的內容已搬到 skills/ 資料夾的 SKILL.md，執行時才載入
CHECK_KINDS = ["可能漏掉的要求", "文件之間說法不同", "驗收標準與原文不符", "來源或依據有疑慮"]
MARKS = ["未處理", "已採納", "不採納", "誤判"]  # 不採納：提醒沒錯，但組長有其他依據不改
MISS = "漏判"  # 審核 Agent 判「達到」，組長看出其實沒達到


def _goal_text(goals):
    return "\n".join(
        f"G{i}【來源：{g['source']}】{g['item']}\n　驗收標準：{g['criteria'] or ''}\n　依據：{g['basis'] or ''}"
        for i, g in enumerate(goals, 1)
    )


def check_goals(pid, stage, trigger="組長要求"):
    """請審核 Agent 對照老師文件檢查目標清單。結果存在 stages.goal_check，回傳檢查結果。"""
    goals = db.list_goals(pid, stage)
    if not goals:
        raise LLMError("還沒有目標可以檢查。")
    m = collect_materials(pid, stage)
    parts = [("本階段的作業要求與範本", m["requirements"]), ("評分標準" + m["rubric_note"], m["rubric"]),
             ("其他補充資料（課程頁文字、行程等，不是作業要求本身）", m.get("others", ""))]
    if stage == "期末":
        parts.append(("老師對期中的回饋", m["mid_feedback"]))
    gtext = _goal_text(goals)
    used = sum(len(t) for _, t in parts) + len(gtext)
    note = ""
    if stage == "期末" and m["mid_output"]:
        # 期中計畫書很長，期末規劃通常寫在後段，超過預算時只送後段
        room = max(review_budget() - used, 0)
        mid = m["mid_output"]
        if len(mid) > room:
            mid = mid[-room:] if room else ""
            note = f"（期中成果共 {len(m['mid_output'])} 字，只節錄最後 {room} 字）"
        if mid:
            parts.append(("期中成果" + note, mid))
    docs = "\n\n".join(f"【{name}】\n{text}" for name, text in parts if text)
    from agents.main_agent import topic_block
    prompt = (f"【專題目前的狀態（組長已經決定的事）】\n{topic_block(pid, stage)}\n\n"
              f"{docs}\n\n【主控 Agent 整理的目標清單】\n{gtext}\n")
    system, skill = skills.system_for("goal-check", project_id=pid)
    print(f"目標檢查：" + ("（模擬模式，不會送出）準備" if gate.is_mock() else "") + f"送出約 {len(prompt) + len(system)} 字給審核模型 {note}")
    result = gate.call_json("檢查目標", prompt, model=review_model(), system=system, project_id=pid, task="check_goals")

    # 重新檢查時，和上次相同的提醒保留組長的標記
    old = load_check(db.get_stage(pid, stage)) or {}
    old_marks = {_item_key(x): x for x in old.get("items", [])}
    items = []
    for kind in CHECK_KINDS:
        for x in result.get(kind, []) or []:
            if isinstance(x, dict) and any(str(v).strip() for v in x.values()):
                it = {"kind": kind, **{k: str(v) for k, v in x.items()}, "mark": "未處理"}
                prev = old_marks.get(_item_key(it))
                if prev:
                    it["mark"], it["reason"] = prev.get("mark", "未處理"), prev.get("reason", "")
                    it["decision"] = prev.get("decision", "")
                items.append(it)
    verify_quotes(pid, items)
    data = {"items": items, "summary": str(result.get("整體說明", "")), "model": llm.last_model, "note": note,
            "trigger": trigger}
    db.update_stage(pid, stage, goal_check=json.dumps(data, ensure_ascii=False), goal_check_at=db.now())
    db.log(pid, "審核Agent", "檢查目標清單", basis=f"Skill：{skill}，{trigger}，對照老師文件{note}",
           result=f"{len(items)} 項提醒（模型：{llm.last_model}）", stage=stage)
    auto_fix(pid, stage)
    data = load_check(db.get_stage(pid, stage)) or data
    return data


def _item_key(x):
    return (x.get("kind"), (x.get("原文") or (x.get("原文A") or "") + (x.get("原文B") or "")).strip())


# ---------- 原文核對：不用模型，確認審核 Agent 引用的原文真的出自老師的文件 ----------
FOUND, PARTIAL = 0.85, 0.7  # 相似度門檻：八成五以上算找到，七成以上算部分相符


def normalize(text):
    """統一全形半形，去掉空白與標點，只比對文字本身。PDF 斷行、多餘空格都不會影響結果。"""
    text = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in text if ch.isalnum())


def quote_score(quote, corpus):
    """回傳 (最高相似度, 數字是否都對得上)。原文太短無法判斷時回傳 (None, True)。
    數字另外比對，因為「500 字」被改成「800 字」時，整句相似度仍然很高，只看相似度會漏掉。"""
    q = normalize(quote)
    if len(q) < 6:
        return None, True
    nums = re.findall(r"\d+", q)
    if q in corpus:
        return 1.0, True
    n, best, best_win = len(q), 0.0, ""
    step = max(1, n // 4)
    for i in range(0, max(1, len(corpus) - n + 1), step):
        window = corpus[max(0, i - n // 5): i + n + n // 5]  # 視窗前後稍微放大，容許模型少抄或多抄幾個字
        sm = SequenceMatcher(None, q, window, autojunk=False)
        if sm.real_quick_ratio() < best or sm.quick_ratio() < best:
            continue
        r = sm.ratio() * (len(q) + len(window)) / (2 * len(q))  # 只看原文被涵蓋的比例，不因視窗較長而扣分
        if r > best:
            best, best_win = min(r, 1.0), window
    return best, all(x in best_win for x in nums)


def quote_label(result):
    score, nums_ok = result if isinstance(result, (tuple, list)) else (result, True)
    if score is None:
        return "原文太短，無法核對"
    if score >= PARTIAL and not nums_ok:
        return "⚠ 文字相近，但數字和老師的文件不一樣"
    if score >= FOUND:
        return "✓ 原文已核對"
    if score >= PARTIAL:
        return f"△ 部分相符（{score:.0%}），請對照原文"
    return "⚠ 老師的文件中找不到這段原文"


def project_corpus(pid):
    return normalize("\n".join(d["text"] or "" for d in db.list_documents(pid)))


def verify_quotes(pid, items):
    """替每項提醒算出原文相似度，存在 quote_score。"""
    corpus = project_corpus(pid)
    for it in items:
        if it.get("原文"):
            it["quote_score"] = list(quote_score(it["原文"], corpus))
        for side in ("A", "B"):  # 文件之間說法不同：兩邊的原文都要核對
            if it.get(f"原文{side}"):
                it[f"quote_score{side}"] = list(quote_score(it[f"原文{side}"], corpus))
    return items


def load_check(stage_row):
    try:
        return json.loads(stage_row["goal_check"] or "null")
    except json.JSONDecodeError:
        return None


def save_marks(pid, stage, data):
    db.update_stage(pid, stage, goal_check=json.dumps(data, ensure_ascii=False))


GOAL_SOURCES = ["老師要求", "老師評分標準", "老師回饋", "期中計畫", "本組規劃", "Agent建議", "組長新增"]


def _goal_index(it, goals):
    code = strip_code(it.get("目標", ""))
    if code and code[1:].isdigit() and 1 <= int(code[1:]) <= len(goals):
        return int(code[1:]) - 1
    return None


FIELD_LABEL = {"source": "來源", "criteria": "驗收標準", "basis": "依據"}


def doc_names(pid, stage):
    return [d["filename"] for d in db.list_documents(pid, stage)]


def match_doc(text, names):
    """審核 Agent 建議補進依據的文件，要真的是這個專題的文件才算。"""
    t = (text or "").strip().strip("《》「」").strip()
    if not t:
        return None
    for n in names:
        if n == t or n in t or n.rsplit(".", 1)[0] == t or (len(t) >= 6 and t in n):
            return n
    return None


def has_suggestion(it):
    return bool(it.get("建議來源") or it.get("建議依據") or it.get("建議驗收標準"))


def goal_changes(it, row, names):
    """審核 Agent 對一項目標的具體建議裡，還沒改進目標的部分：{欄位: 新值}。"""
    ch = {}
    if it["kind"] == "來源或依據有疑慮":
        if it.get("建議來源") in GOAL_SOURCES and it["建議來源"] != row["source"]:
            ch["source"] = it["建議來源"]
        n = match_doc(it.get("建議依據"), names)
        if n and n not in (row["basis"] or ""):
            base = (row["basis"] or "").strip().rstrip("、")
            ch["basis"] = (base + "、" if base else "") + f"《{n}》"
    elif it["kind"] == "驗收標準與原文不符":
        v = (it.get("建議驗收標準") or "").strip()
        if v and v != (row["criteria"] or "").strip():
            ch["criteria"] = v
    return ch


def auto_changes(a):
    """自動修正的紀錄（舊版只記一個欄位）。"""
    return a.get("changes") or [{"field": a["field"], "old": a["old"], "new": a["new"]}]


def auto_fix(pid, stage):
    """Agent 互相修正：審核 Agent 對來源、依據、驗收標準提出具體建議時，主控 Agent 直接改進目標。
    只改有原文或文件可以核對的地方（驗收標準要原文核對通過，依據要是專題裡真的有的文件），而且只在目標還沒確認時改。
    組長已經標成已採納、但還沒改進去的也一起改。漏掉的要求、文件說法不同需要判斷，留給組長。每一項都記下改前改後，組長可以復原。"""
    check = load_check(db.get_stage(pid, stage)) or {}
    goals = db.list_goals(pid, stage)
    if not check.get("items") or not goals or any(g["status"] == "已確認" for g in goals):
        return []
    rows = [dict(g) for g in goals]
    names = doc_names(pid, stage)
    done = []
    for it in check["items"]:
        if it.get("auto") or it["mark"] not in ("未處理", "已採納"):
            continue
        gi = _goal_index(it, rows)
        if gi is None:
            continue
        if it["kind"] == "驗收標準與原文不符" and not quote_label(it.get("quote_score") or [None, True]).startswith("✓"):
            continue
        ch = goal_changes(it, rows[gi], names)
        if not ch:
            continue
        it["auto"] = {"goal": f"G{gi + 1}", "changes": [{"field": f, "old": rows[gi][f], "new": v} for f, v in ch.items()],
                      "by_mark": it["mark"] == "已採納"}  # 組長先標了已採納，只是還沒改進去
        rows[gi].update(ch)
        done.append(it)
    if done:
        db.replace_goals(pid, stage, rows, "待確認", by="主控Agent")
        save_marks(pid, stage, check)
        db.log(pid, "主控Agent", "依審核提醒自動修正目標", basis="審核Agent的提醒（有原文或具體建議的部分）",
               result="、".join(x["auto"]["goal"] + " " + "與".join(FIELD_LABEL[c["field"]] for c in x["auto"]["changes"]) for x in done),
               stage=stage)
    return done


def undo_fix(pid, stage, i):
    """組長復原一項自動修正。"""
    check = load_check(db.get_stage(pid, stage)) or {}
    it = check["items"][i]
    a = it.get("auto")
    if not a:
        return
    rows = [dict(g) for g in db.list_goals(pid, stage)]
    gi = int(a["goal"][1:]) - 1
    changed = False
    for c in auto_changes(a):
        if 0 <= gi < len(rows) and rows[gi][c["field"]] == c["new"]:
            rows[gi][c["field"]], changed = c["old"], True
    if changed:
        db.replace_goals(pid, stage, rows, "待確認")
    it["auto"] = None
    it["mark"] = "誤判"
    save_marks(pid, stage, check)
    db.log(pid, "組長", "復原自動修正", basis=a["goal"],
           result="、".join(f"{FIELD_LABEL[c['field']]}：{c['new']} → {c['old']}" for c in auto_changes(a))[:200], stage=stage)


# ---------- 不用模型的檢查 ----------
SOURCE_TYPES = {
    "老師評分標準": ("評分標準", "作業要求", "範本"),
    "老師回饋": ("老師回饋",),
    "期中計畫": ("成果文件",),
}


def rule_checks(pid, stage, goals):
    """用一般程式檢查：依據指到的文件類型和來源不符、驗收標準空白、項目重複。"""
    docs = db.list_documents(pid)
    found = []
    seen = {}
    for i, g in enumerate(goals, 1):
        code = f"G{i}"
        if not (g["criteria"] or "").strip():
            found.append(f"{code}「{g['item']}」沒有驗收標準，之後審核時無法判斷是否達成。")
        key = g["item"].strip()
        if key in seen:
            found.append(f"{code} 和 {seen[key]} 的項目名稱相同，可能重複。")
        seen.setdefault(key, code)
        expect = SOURCE_TYPES.get(g["source"])
        basis = g["basis"] or ""
        if not expect or not basis:
            continue
        hit = [d for d in docs if Path(d["filename"]).stem and Path(d["filename"]).stem in basis]
        if hit:
            if not any(db.has_type(d, *expect) for d in hit):
                names = "、".join(f"《{d['filename']}》（{d['doc_type']}）" for d in hit)
                found.append(f"{code}「{g['item']}」的來源是「{g['source']}」，但依據指向 {names}，類別對不上。")
            continue
        # 依據沒寫出檔名時，用關鍵字粗略判斷
        hint = KEYWORD_HINTS.get(g["source"])
        if hint and any(w in basis for w in hint[0]) and not any(w in basis for w in hint[1]):
            found.append(f"{code}「{g['item']}」的來源是「{g['source']}」，但依據「{basis[:30]}」看起來{hint[2]}，請確認來源。")
    return found


# 來源：(依據中出現就可疑的字, 出現就不可疑的字, 說明)
KEYWORD_HINTS = {
    "期中計畫": (("期末",), ("期中",), "是期末的文件"),
    "老師回饋": (("範本", "規準", "撰寫說明"), ("評語", "回饋", "意見", "建議"), "是範本或評分規準"),
    "老師評分標準": (("期中報告",), ("範本", "規準", "評分", "說明"), "是期中報告"),
}


def strip_code(text):
    """從「G3」或「G3 項目名稱」取出目標編號。"""
    m = re.search(r"G\d+", text or "")
    return m.group(0) if m else ""


# ---------- 成果審核：逐任務對照完成標準 ----------
# SYSTEM_REVIEW 的內容已搬到 skills/ 資料夾的 SKILL.md，執行時才載入
RESULTS = ["達到", "部分達到", "未達到", "無法判斷"]
REVIEW_CHARS = 60000  # 每個任務送出的成果上限，Gemini 讀得下，但省一點額度


QUICK = "全部目標"  # 快速審核：不分工，整份成果直接對照這個階段的目標
QUICK_NAME = "對照本階段的目標（快速審核）"
FORM_TASK_TYPE = {"簡報": "簡報製作", "程式": "系統開發", "書面報告": "文件撰寫"}


def quick_task(pid, stage, filename=""):
    """快速審核用的虛擬任務：完成標準就是每一項目標的驗收標準。小型作業不用先分工也能審核。"""
    goals = db.list_goals(pid, stage)
    crit = "\n".join(f"G{i} {g['item']}：{g['criteria'] or ''}" for i, g in enumerate(goals, 1))
    return {"code": QUICK, "name": QUICK_NAME, "task_type": FORM_TASK_TYPE.get(rb.form_of_file(filename), "其他"),
            "description": "這個階段沒有分工，整份成果直接對照每一項目標，逐項判斷有沒有做到。",
            "criteria": crit, "goal_refs": "", "deliverable": "", "line": "", "assignee": "", "workload": None,
            "phase": "", "depends_on": ""}


def task_map(pid, stage, filename=""):
    """任務編號對應任務，包含快速審核的虛擬任務。"""
    out = {t["code"]: t for t in db.list_tasks(pid, stage)}
    out[QUICK] = quick_task(pid, stage, filename)
    return out


def _task_context(pid, stage, task):
    goals = db.list_goals(pid, stage)
    gmap = {f"G{i}": g for i, g in enumerate(goals, 1)}
    refs = [r for r in db.split_refs(task["goal_refs"]) if r in gmap]
    gtext = "\n".join(f"{r} {gmap[r]['item']}：{gmap[r]['criteria'] or ''}" for r in refs)
    crit = [c.strip("-・ ") for c in (task["criteria"] or "").splitlines() if c.strip()]
    return crit, gtext


def review_submission(pid, stage, sid, codes=None, keep_others=False):
    """請審核 Agent 逐任務檢查一份成果。每個任務只送它負責的段落（整份報告會依章節切開）。"""
    sub = db.get_submission(sid)
    chunks = json.loads(sub["chunks"] or "[]")
    mapping = json.loads(sub["mapping"] or "{}")
    verify = json.loads(sub["verify"] or "[]")
    tasks = task_map(pid, stage, sub["filename"])
    codes = codes or [c for c in db.split_refs(sub["task_codes"]) if c in tasks]
    if not codes:
        raise LLMError("這份成果還沒有對應到任何任務，請先指定任務。")
    old = json.loads(sub["review"] or "{}")
    # 組長改了對應的任務時，已經不對應的任務，舊的審核結果一起移除。製作 Agent 只重審部分任務時則保留
    result = dict(old) if keep_others else {k: v for k, v in old.items() if k in codes}
    corpus = normalize(sub["text"] or "")
    warn = "\n".join(f"- {v['item']}：{v['detail']}" for v in verify if v["level"] == "warn") or "（沒有發現問題）"
    for code in codes:
        t = tasks[code]
        # 適用的規則：依檔案類型決定形式，看不出來時依任務類型
        form = rb.form_of_file(sub["filename"]) or rb.form_of_task(t["task_type"])
        wrules, _ = rb.applicable(pid, form, "寫作")
        rrules, _ = rb.applicable(pid, form, "審核")
        idx = mapping.get(code)
        parts = [chunks[i] for i in idx] if idx else chunks
        content = "\n\n".join(f"【{c['title']}】\n{c['text']}" for c in parts)[:REVIEW_CHARS]
        crit, gtext = _task_context(pid, stage, t)
        prompt = (f"【任務】{t['code']} {t['name']}（{t['task_type']}）\n【要做什麼】{t['description'] or ''}\n"
                  f"【完成標準】\n" + "\n".join(f"- {c}" for c in crit) +
                  f"\n【對應的目標】\n{gtext or '（無）'}\n【交付格式】{t['deliverable'] or ''}\n"
                  f"【程式核驗發現的問題】\n{warn}\n")
        if rrules:
            prompt += f"\n【組長確認過的審核規則（判斷時要遵守）】\n{rb.rules_text(rrules)}\n"
        prompt += (f"\n【寫作規則（只用來提出風格建議，不影響達到與否的判斷）】\n{rb.rules_text(wrules) if wrules else '（沒有，風格建議請輸出空陣列）'}\n"
                   f"\n【組員交回的成果：{sub['filename']}】\n{content}\n")
        system, skill = skills.system_for("result-review", project_id=pid, form=form)
        print(f"成果審核：{code} " + ("（模擬模式，不會送出）準備" if gate.is_mock() else "") + f"送出約 {len(prompt) + len(system)} 字給審核模型")
        out = gate.call_json("成果審核（舊版流程）", prompt, model=review_model(), system=system, project_id=pid, task="review_submission")
        prev = {x.get("標準"): x for x in (old.get(code, {}).get("items") or [])}
        items = []
        for x in out.get("判斷", []) or []:
            if not isinstance(x, dict):
                continue
            it = {k: str(v) for k, v in x.items()}
            if it.get("結果") not in RESULTS:
                it["結果"] = "無法判斷"
            if it.get("依據"):
                # 送給模型的段落前面有【段落名稱】，模型可能連標題一起抄，核對時先拿掉
                it["quote_score"] = list(quote_score(re.sub(r"【[^】]*】", " ", it["依據"]), corpus))
            if it["結果"] == "達到":
                score, nums_ok = it.get("quote_score") or (None, True)
                if score is None or score < FOUND or not nums_ok:
                    # 說「達到」就要拿得出證據。依據在成果裡核對不到，改成無法判斷，交給組長看
                    it["結果"], it["原判"] = "無法判斷", "達到"
                    it["程式提醒"] = ("審核 Agent 判為達到，但沒有附上依據" if not it.get("依據") else
                                    "審核 Agent 判為達到，但它引用的依據在成果中核對不到") + "，請你確認"
            p = prev.get(it.get("標準"))
            # 重新審核時，同一條標準的判斷沒變，才保留組長的標記
            keep = p and p.get("結果") == it["結果"]
            it["mark"], it["reason"] = (p.get("mark", "未處理"), p.get("reason", "")) if keep else ("未處理", "")
            items.append(it)
        style = _style_items(out.get("風格建議"), wrules, corpus, old.get(code, {}).get("style") or [])
        result[code] = {"items": items, "summary": str(out.get("整體說明", "")), "model": llm.last_model,
                        "at": db.now(), "chunks": [c["title"] for c in parts], "style": style,
                        "rules": [r["id"] for r in wrules], "review_rules": [r["id"] for r in rrules]}
        counts = {r: sum(1 for i in items if i["結果"] == r) for r in RESULTS}
        db.log(pid, "審核Agent", "審核組員成果", basis=f"Skill：{skill}，{sub['filename']} 第 {sub['version_no']} 版"
               + (f"，審核規則 {len(rrules)} 條、寫作規則 {len(wrules)} 條" if rrules or wrules else ""),
               result=f"{code}：" + "、".join(f"{k} {v}" for k, v in counts.items() if v)
                      + (f"，風格建議 {len(style)} 項" if style else "") + f"（模型：{llm.last_model}）",
               stage=stage)
    db.update_submission(sid, review=json.dumps(result, ensure_ascii=False), status="已審核")
    return result


STYLE_MARKS = ["未處理", "已採納", "不採納"]  # 風格建議只是提醒，採納的才會交給製作 Agent 或放進退回說明


def _style_items(raw, wrules, corpus, prev):
    """風格建議：規則編號要是這次提供的規則，原文要在成果裡核對得到，核對不到就不列出。"""
    ids = {f"R{r['id']}": r for r in wrules}
    old = {(x.get("規則"), normalize(x.get("原文"))): x for x in prev}
    out = []
    for x in raw or []:
        if not isinstance(x, dict):
            continue
        rid, quote = str(x.get("規則", "")).strip(), str(x.get("原文", "")).strip()
        if rid not in ids or not quote:
            continue
        score, nums_ok = quote_score(re.sub(r"【[^】]*】", " ", quote), corpus)
        if score is None or score < FOUND:
            continue
        it = {"規則": rid, "規則內容": ids[rid]["content"], "原文": quote, "建議": str(x.get("建議", "")).replace("；", "，"),
              "mark": "未處理"}
        p = old.get((rid, normalize(quote)))
        if p:
            it["mark"] = p.get("mark", "未處理")
        out.append(it)
    return out
