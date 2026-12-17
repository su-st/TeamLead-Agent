"""製作 Agent：依組長採納的審核意見，產生退回說明，或做出一份修改副本。

規則（組長決定的 B 規則）：新增的內容只能來自專題裡已有的資料，並註明來源，
由程式核對來源是否真的存在。找不到依據就留下「［待補：…］」，不自己編。
"""
import copy
import io
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

import db
from core import gate
import rulebook as rb
import skills
import review_tools as rt
from agents import review_agent as ra
from llm import LLMError, generate_json, main_model

TARGET_MARKS = ("已採納", ra.MISS)  # 組長確認要改的：採納的提醒，以及組長自己抓到的漏判
EDITABLE = (".docx", ".pptx", ".ipynb", ".md", ".txt")
AGENT_SOURCE = "製作Agent"
MAX_ROUNDS = 2
POOL_CHARS = 40000  # 送給製作 Agent 參考的專題資料上限
NEW_NUM = re.compile(r"(?<![\d.])(\d+\.\d+%?|\d+(?:\.\d+)?\s*%|\d{3,})")
NEW_CITE = re.compile(r"[A-Z][A-Za-z\-']+(?:\s+et\s+al\.)?,?\s*\(?(?:19|20)\d{2}\)?")


def _flat(s):
    return re.sub(r"\s+", " ", s or "").strip()


# ---------- 要改的項目 ----------
STYLE = "風格建議"


def targets(sub):
    """組長標成已採納或漏判的項目，加上採納的風格建議，依任務分組。"""
    out = {}
    for code, v in json.loads(sub["review"] or "{}").items():
        for it in v.get("items", []):
            if it.get("mark") in TARGET_MARKS:
                out.setdefault(code, []).append(it)
        for x in v.get("style") or []:
            if x.get("mark") == "已採納":
                out.setdefault(code, []).append({"標準": f"寫作規則 {x['規則']}：{x.get('規則內容', '')}", "結果": STYLE,
                                                 "依據": x.get("原文", ""), "修改建議": x.get("建議", ""), "說明": "",
                                                 "mark": "已採納", "style": True})
    return out


def _task_chunks(sub, code):
    chunks = json.loads(sub["chunks"] or "[]")
    idx = json.loads(sub["mapping"] or "{}").get(code)
    return [chunks[i] for i in idx if i < len(chunks)] if idx else chunks


def _locate(sub, code, quote):
    """依據出現在哪一段。找不到就回傳這個任務看過的段落。"""
    parts = _task_chunks(sub, code)
    if quote:
        q = re.sub(r"【[^】]*】", " ", quote)
        best = max(parts, key=lambda c: ra.quote_score(q, ra.normalize(c["text"]))[0] or 0, default=None)
        if best and (ra.quote_score(q, ra.normalize(best["text"]))[0] or 0) >= ra.PARTIAL:
            return best["title"]
    titles = [c["title"] for c in parts]
    return "、".join(titles[:3]) + ("等段落" if len(titles) > 3 else "")


# ---------- 退回說明 ----------
def return_note(pid, stage, sid, include_verify=True, reply_due=None):
    """整理成可以直接貼到 LINE 給組員的修改說明。只放組長確認過的項目，不呼叫模型。
    reply_due：和組員約定的回覆期限。期限前組長要請製作 Agent 修改時，系統會提醒。"""
    sub = db.get_submission(sid)
    tasks = ra.task_map(pid, stage, sub["filename"])
    tg = targets(sub)
    warns = [v for v in json.loads(sub["verify"] or "[]") if v["level"] == "warn"] if include_verify else []
    hello = f"{sub['author']} 你好" if sub["author"] and "Agent" not in sub["author"] else "大家好"
    out = [f"{hello}，這是「{sub['filename']}」（第 {sub['version_no']} 版）需要修改的地方：", ""]
    for code, items in tg.items():
        t = tasks.get(code)
        out.append(f"【{t['name']}】" if code == ra.QUICK else f"【{code} {t['name'] if t else ''}】")
        for n, it in enumerate(items, 1):
            label = "沒有達到" if it.get("mark") == ra.MISS else it["結果"]
            if it.get("style"):
                out.append(f"{n}. 寫法建議：{it.get('標準', '')}")
                out.append(f"   原文：「{it.get('依據', '')[:60]}」")
                out.append(f"   建議：{(it.get('修改建議') or '').strip()}")
                continue
            out.append(f"{n}. {label}：{it.get('標準', '')}")
            out.append(f"   位置：{_locate(sub, code, it.get('依據', ''))}")
            fix = it.get("reason") if it.get("mark") == ra.MISS else it.get("修改建議")
            out.append(f"   要改的地方：{(fix or '請補上符合這條標準的內容').strip()}")
        out.append("")
    if warns:
        out.append("【檔案檢查】")
        out += [f"- {v['item']}：{v['detail']}" for v in warns]
        out.append("")
    if reply_due:
        out.append(f"麻煩在 {reply_due.month}/{reply_due.day} 前改好，或先回覆我預計什麼時候可以完成。"
                   "如果來不及或需要我幫忙，也請直接跟我說。")
    out.append("改好後放回原本的子資料夾，檔名不要改，系統會自動記成新版本並重新檢查。有問題再跟我說，謝謝！")
    text = "\n".join(out).replace("；", "，")
    if reply_due:
        db.set_meta(f"reply_due:{sid}", reply_due.isoformat())
    db.log(pid, "製作Agent", "產生退回說明", basis=f"{sub['filename']} 第 {sub['version_no']} 版",
           result=f"{sum(len(v) for v in tg.values())} 項修改、{len(warns)} 項檔案檢查"
                  + (f"，約定 {reply_due.isoformat()} 前回覆" if reply_due else ""), stage=stage)
    return text


def reply_status(sid, today=None):
    """約定回覆期限的狀況：(期限, 是否還沒到期)。沒有約定回傳 (None, False)。期限當天也算還沒到。"""
    from datetime import date
    due = db.get_meta(f"reply_due:{sid}")
    if not due:
        return None, False
    due = date.fromisoformat(due)
    return due, (today or date.today()) <= due


# ---------- 可以引用的專題資料 ----------
def source_pool(pid, stage, sub):
    """專題裡已有的資料：其他組員最新版的成果（ipynb 只取輸出）與老師的文件。"""
    pool, seen = [], set()
    for s in db.list_submissions(pid, stage):  # 由新到舊，每份只取最新版
        key = s["source_key"] or f"id{s['id']}"
        if s["id"] == sub["id"] or s["source"] == AGENT_SOURCE or key in seen:
            continue
        seen.add(key)
        if s["filename"].lower().endswith(".ipynb"):
            outs = [c["text"].split("[輸出]", 1)[1].strip() for c in json.loads(s["chunks"] or "[]") if "[輸出]" in c["text"]]
            text = "\n".join(outs)
        else:
            text = s["text"] or ""
        if text.strip():
            pool.append({"name": s["filename"], "text": text[:12000]})
    for d in db.list_documents(pid, stage):
        if d["text"] and not db.has_type(d, "名單"):  # 名單有同學的學號姓名，不給製作 Agent
            pool.append({"name": d["filename"], "text": d["text"][:8000]})
    total, kept = 0, []
    for x in pool:  # 組員成果排前面，數字最常來自那裡
        if total + len(x["text"]) > POOL_CHARS:
            continue
        kept.append(x)
        total += len(x["text"])
    return kept


# ---------- 程式核對每一處修改 ----------
def check_edit(e, file_text, pool, own_text):
    """回傳 (可以套用, 原因, 核對過的來源)。"""
    if e["方式"] not in ("取代", "插在後面"):
        return False, "修改方式不明", []
    if not e["原文"] or _flat(e["原文"]) not in _flat(file_text):
        return False, "「原文」在成果中找不到，可能是 Agent 抄錯", []
    names = {x["name"]: x for x in pool}
    ok_src, bad = [], []
    for s in e.get("來源") or []:
        src = names.get(s.get("檔案", ""))
        if not src:
            bad.append(f"沒有「{s.get('檔案', '')}」這份資料")
            continue
        score, nums_ok = ra.quote_score(s.get("原文", ""), ra.normalize(src["text"]))
        if score is None or score < ra.FOUND or not nums_ok:
            bad.append(f"「{s.get('檔案', '')}」裡核對不到引用的原文")
        else:
            ok_src.append(s)
    if bad:
        return False, "、".join(bad), ok_src
    # 修改後新出現的數字與文獻，必須在核對過的來源或原本的成果裡找得到
    evidence = _flat(" ".join(s.get("原文", "") for s in ok_src)) + " " + _flat(own_text)
    added = _flat(e["修改後"]).replace("［待補", "")
    nums = [n for n in NEW_NUM.findall(added) if n not in _flat(e["原文"])]
    miss = [n for n in nums if n.replace(" ", "") not in evidence.replace(" ", "")]
    cites = [c for c in NEW_CITE.findall(added) if _flat(c) not in evidence]
    if miss or cites:
        return False, "新增的" + "、".join(miss + cites) + " 找不到來源", ok_src
    return True, "", ok_src


# ---------- 把修改套進檔案 ----------
def _apply_docx(data, edits):
    """Word 用真正的追蹤修訂（D4，期中承諾 F6）：組員在 Word 可以逐項接受或拒絕，其他文字的格式不變。"""
    from core import word_revise
    return word_revise.revise(data, edits)


def _apply_pptx(data, edits):
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    paras = [p for s in prs.slides for sh in s.shapes if sh.has_text_frame for p in sh.text_frame.paragraphs]
    for e in edits:
        target = next((p for p in paras if _flat(e["原文"]) in _flat("".join(r.text for r in p.runs))), None)
        if target is None:
            e["狀態"], e["原因"] = "沒有套用", "找不到原文所在的段落"
            continue
        full = _flat("".join(r.text for r in target.runs))
        if e["方式"] == "取代":
            new_text = full.replace(_flat(e["原文"]), e["修改後"], 1)
            node = target
        else:
            node_xml = copy.deepcopy(target._p)
            target._p.addnext(node_xml)
            from pptx.text.text import _Paragraph
            node, new_text = _Paragraph(node_xml, target._parent), e["修改後"]
        runs = node.runs
        runs[0].text = new_text
        for r in runs[1:]:
            r._r.getparent().remove(r._r)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _apply_ipynb(data, edits):
    nb = json.loads(data.decode("utf-8", errors="replace"))
    for e in edits:
        cell = next((c for c in nb.get("cells", []) if _flat(e["原文"]) in _flat("".join(c.get("source", [])))), None)
        if cell is None:
            e["狀態"], e["原因"] = "沒有套用", "找不到原文所在的儲存格"
            continue
        if cell.get("cell_type") != "markdown":
            e["狀態"], e["原因"] = "沒有套用", "不修改程式碼，請組員自己改"
            continue
        src = "".join(cell.get("source", []))
        lines = src.split("\n")
        k = next(i for i, ln in enumerate(lines) if _flat(e["原文"]) in _flat(ln)) if any(
            _flat(e["原文"]) in _flat(ln) for ln in lines) else len(lines) - 1
        if e["方式"] == "取代":
            lines[k] = _flat(lines[k]).replace(_flat(e["原文"]), e["修改後"], 1)
        else:
            lines.insert(k + 1, e["修改後"])
        cell["source"] = [ln + "\n" for ln in lines[:-1]] + [lines[-1]]
    return json.dumps(nb, ensure_ascii=False, indent=1).encode("utf-8")


def _apply_text(data, edits):
    lines = data.decode("utf-8", errors="replace").split("\n")
    for e in edits:
        k = next((i for i, ln in enumerate(lines) if _flat(e["原文"]) in _flat(ln)), None)
        if k is None:
            e["狀態"], e["原因"] = "沒有套用", "找不到原文所在的段落"
            continue
        if e["方式"] == "取代":
            lines[k] = _flat(lines[k]).replace(_flat(e["原文"]), e["修改後"], 1)
        else:
            lines.insert(k + 1, e["修改後"])
    return "\n".join(lines).encode("utf-8")


def apply_edits(filename, data, edits):
    ext = Path(filename).suffix.lower()
    todo = [e for e in edits if e["狀態"] in ("已套用", "改成待補")]
    fn = {".docx": _apply_docx, ".pptx": _apply_pptx, ".ipynb": _apply_ipynb}.get(ext, _apply_text)
    return fn(data, todo)


# ---------- 製作 Agent 主流程 ----------
def _ask_maker(pid, stage, sub, data, code, items, pool):
    t = ra.task_map(pid, stage, sub["filename"])[code]
    parts = rt.chunk(sub["filename"], data)
    idx = json.loads(sub["mapping"] or "{}").get(code)
    if idx:  # 整份報告：只給這個任務負責的章節
        titles = {json.loads(sub["chunks"])[i]["title"] for i in idx if i < len(json.loads(sub["chunks"]))}
        parts = [c for c in parts if c["title"] in titles] or parts
    content = "\n\n".join(f"【{c['title']}】\n{c['text']}" for c in parts)[:ra.REVIEW_CHARS]
    todo = "\n".join(
        f"- 標準：{it.get('標準', '')}\n  審核結果：{'組長認為沒有達到' if it.get('mark') == ra.MISS else it['結果']}\n"
        f"  審核說明：{it.get('說明', '')}\n  修改建議：{it.get('修改建議', '')}"
        + (f"\n  組長的說明：{it['reason']}" if it.get("reason") else "") for it in items)
    pool_text = "\n\n".join(f"【來源：{x['name']}】\n{x['text']}" for x in pool) or "（沒有其他資料）"
    wrules, _ = rb.applicable(pid, rb.form_of_file(sub["filename"]) or rb.form_of_task(t["task_type"]), "寫作")
    prompt = (f"【任務】{t['code']} {t['name']}（{t['task_type']}）\n【要做什麼】{t['description'] or ''}\n"
              f"【要修改的項目】\n{todo}\n\n"
              + (f"【寫作規則（修改後的文字要遵守）】\n{rb.rules_text(wrules)}\n\n" if wrules else "")
              + f"【組員交回的成果：{sub['filename']}】\n{content}\n\n"
              f"【可以引用的專題資料】\n{pool_text}\n")
    system, skill = skills.system_for("result-revise", project_id=pid, form=rb.form_of_file(sub["filename"]))
    print(f"成果修改：{code} " + ("（模擬模式，不會送出）準備" if gate.is_mock() else "") + f"送出約 {len(prompt) + len(system)} 字給製作模型")
    out = gate.call_json("製作修改副本", prompt, model=main_model(), system=system, project_id=pid, task="revise_submission")
    edits = []
    for x in out.get("修改", []) or []:
        if isinstance(x, dict):
            e = {k: (v if k == "來源" else str(v)) for k, v in x.items()}
            e["來源"] = [s for s in (e.get("來源") or []) if isinstance(s, dict)]
            e.setdefault("方式", "取代"), e.setdefault("原文", ""), e.setdefault("修改後", "")
            e["任務"] = code
            edits.append(e)
    return edits, str(out.get("整體說明", "")), skill


def _verify_edits(edits, file_text, pool):
    for e in edits:
        if str(e.get("標準", "")).startswith("寫作規則") and e["方式"] != "取代":
            e["狀態"], e["原因"], e["來源核對"] = "沒有套用", "依寫作規則只能改寫原文，不能新增段落", []
            continue
        if _flat(e["修改後"]) and _flat(e["修改後"]) in _flat(file_text):
            e["狀態"], e["原因"], e["來源核對"] = "沒有套用", "檔案裡已經有相同的內容", []
            continue
        ok, why, srcs = check_edit(e, file_text, pool, file_text)
        e["來源核對"] = srcs
        if ok:
            e["狀態"], e["原因"] = "已套用", ""
        elif why.startswith(("「原文」", "修改方式")):
            e["狀態"], e["原因"] = "沒有套用", why  # 找不到要改的位置，不動檔案
        elif str(e.get("標準", "")).startswith("寫作規則"):
            # 風格建議只改寫法，不應該新增內容。新增了核對不到的內容就整段不套用，不留待補
            e["狀態"], e["原因"] = "沒有套用", "依寫作規則改寫時加入了" + why.replace("新增的", "")
        else:
            # B 規則：核對不到來源的內容不放進去，改成待補，讓組長或組員補
            e["原本的修改"], e["方式"] = e["修改後"], "插在後面"
            e["修改後"] = f"［待補：{e.get('標準', '')}。Agent 提出的內容核對不到來源，請自行補上］"
            e["狀態"], e["原因"] = "改成待補", why
            if _flat(e["修改後"]) in _flat(file_text):
                e["狀態"] = "沒有套用"  # 上一輪已經留過同一個待補
    return edits


def _match(std, items):
    best = max(items, key=lambda it: SequenceMatcher(None, std, it.get("標準", "")).ratio(), default=None)
    if best and SequenceMatcher(None, std, best.get("標準", "")).ratio() >= 0.6:
        return best
    return None


def revise(pid, stage, sid, early_reason=""):
    """做一份修改副本：製作 Agent 修改、程式核對、審核 Agent 重審受影響的任務，最多來回兩輪。
    early_reason：還沒到約定的回覆期限（或沒有先退回）就請 Agent 修改的理由，會寫進修改摘要給原負責人。"""
    sub = db.get_submission(sid)
    ext = Path(sub["filename"]).suffix.lower()
    if ext not in EDITABLE:
        raise LLMError("這種檔案無法直接修改，請用退回說明請組員修改。")
    tg = targets(sub)
    if not tg:
        raise LLMError("還沒有要修改的項目。請先把要改的判斷標成「已採納」，或在達到的項目勾「漏判」。")
    data = db.file_path(sub["path"]).read_bytes()
    pool = source_pool(pid, stage, sub)
    rounds, todo = [], {c: list(v) for c, v in tg.items()}
    new_sid = None
    try:
        _rounds(pid, stage, sub, data, pool, todo, rounds)
    finally:
        # 中途失敗也把已經做好的部分記下來，組長看得到做到哪裡
        new_sid = rounds[-1].get("sid") if rounds else None
        if new_sid:
            _finish_copy(pid, stage, sub, new_sid, tg, rounds, early_reason)
    return new_sid


def _rounds(pid, stage, sub, data, pool, todo, rounds):
    new_sid, skill = None, ""
    for rnd in range(1, MAX_ROUNDS + 1):
        file_text = rt.read_text(sub["filename"], data)
        edits, notes = [], {}
        for code, items in todo.items():
            es, note, skill = _ask_maker(pid, stage, sub, data, code, items, pool)
            edits += _verify_edits(es, file_text, pool)
            notes[code] = note
        data = apply_edits(sub["filename"], data, edits)
        rounds.append({"round": rnd, "edits": edits, "notes": notes})
        db.log(pid, "製作Agent", "修改成果", basis=f"Skill：{skill}，{sub['filename']} 第 {sub['version_no']} 版，第 {rnd} 輪",
               result="、".join(f"{s} {sum(1 for e in edits if e['狀態'] == s)}" for s in ("已套用", "改成待補", "沒有套用")),
               stage=stage)
        new_sid = _save_copy(pid, stage, sub, data, new_sid)
        rounds[-1]["sid"] = new_sid
        ra.review_submission(pid, stage, new_sid, codes=list(todo), keep_others=True)
        review = json.loads(db.get_submission(new_sid)["review"] or "{}")
        left = {}
        for code, items in todo.items():
            for it in items:
                if it.get("style"):
                    continue  # 風格建議只改一輪，最後看原文還在不在
                now = _match(it.get("標準", ""), review.get(code, {}).get("items", []))
                if not now or now["結果"] != "達到":
                    left.setdefault(code, []).append({**it, **({"說明": now.get("說明", ""), "修改建議": now.get("修改建議", "")} if now else {})})
        todo = left
        if not todo:
            break


def _save_copy(pid, stage, sub, data, existing=None):
    """修改副本存成新的成果紀錄，不覆蓋組員的原檔。第二輪直接更新同一份副本。"""
    chunks = rt.chunk(sub["filename"], data)
    old_chunks = json.loads(sub["chunks"] or "[]")
    mapping = {}
    for code, idx in json.loads(sub["mapping"] or "{}").items():
        titles = {old_chunks[i]["title"] for i in idx if i < len(old_chunks)}
        mapping[code] = [i for i, c in enumerate(chunks) if c["title"] in titles]
    stem, ext = Path(sub["filename"]).stem, Path(sub["filename"]).suffix
    name = f"{stem}_Agent修改副本{ext}"
    folder = db.DATA_DIR / "projects" / str(pid) / stage / "成果"
    folder.mkdir(parents=True, exist_ok=True)
    fields = dict(text=rt.read_text(name, data), chunks=json.dumps(chunks, ensure_ascii=False),
                  mapping=json.dumps(mapping), status="審核中")
    if existing:
        path = db.file_path(db.get_submission(existing)["path"], must_exist=False)
        path.write_bytes(data)
        db.update_submission(existing, **fields)
        sid = existing
    else:
        key = f"{sub['source_key'] or 'id' + str(sub['id'])}（Agent 修改副本）"
        same = [s for s in db.list_submissions(pid, stage) if s["source_key"] == key]
        path = folder / f"{len(db.list_submissions(pid, stage)) + 1}_{rt.safe_name(name)}"
        path.write_bytes(data)
        sid = db.add_submission(project_id=pid, stage=stage, line=sub["line"], task_codes=sub["task_codes"],
                                filename=name, path=db.store_path(path), source=AGENT_SOURCE, source_key=key,
                                version_no=len(same) + 1, author="組長運用 Agent", **fields)
    db.update_submission(sid, verify=json.dumps(rt.verify(pid, stage, name, chunks), ensure_ascii=False))
    return sid


def _finish_copy(pid, stage, sub, new_sid, tg, rounds, early_reason=""):
    """沒有修改到的任務，沿用原版的審核結果。記下每一處修改與最後有沒有解決。"""
    copy_sub = db.get_submission(new_sid)
    review = json.loads(copy_sub["review"] or "{}")
    for code, v in json.loads(sub["review"] or "{}").items():
        review.setdefault(code, v)
    result = []
    copy_text = _flat(copy_sub["text"])
    for code, items in tg.items():
        for it in items:
            if it.get("style"):
                gone = _flat(it.get("依據", "")) not in copy_text
                result.append({"任務": code, "標準": it.get("標準", ""), "修改前": STYLE, "修改後": "已修改" if gone else "未修改"})
                continue
            now = _match(it.get("標準", ""), review.get(code, {}).get("items", []))
            after = now["結果"] if now else "無法判斷"
            if it.get("mark") == ra.MISS and after == "達到":
                after = "請你確認"  # 審核 Agent 原本就判為達到，它再說達到不能代表已經改好
            result.append({"任務": code, "標準": it.get("標準", ""), "修改前": it["結果"] if it.get("mark") != ra.MISS else "漏判",
                           "修改後": after})
    done = copy_sub["status"] != "審核中"
    db.update_submission(new_sid, review=json.dumps(review, ensure_ascii=False), status="已審核" if done else "審核失敗",
                         revision=json.dumps({"from": sub["id"], "from_version": sub["version_no"], "rounds": rounds,
                                              "targets": result, "early_reason": early_reason}, ensure_ascii=False))
    solved = sum(1 for r in result if r["修改後"] == "達到")
    db.log(pid, "審核Agent", "重新審核修改副本", basis=copy_sub["filename"],
           result=f"{len(result)} 項要修改的標準中，{solved} 項達到（共 {len(rounds)} 輪）", stage=stage)


CONTRIB = "原負責人完成初稿，組長運用 Agent 協助調整"  # 貢獻紀錄的中性寫法


def adopt(pid, stage, sid):
    """組長決定採用修改副本，記進貢獻紀錄。"""
    sub = db.get_submission(sid)
    rev = json.loads(sub["revision"] or "{}")
    orig = db.get_submission(rev.get("from")) if rev.get("from") else None
    db.update_submission(sid, status="已採用")
    db.log(pid, "組長", "採用 Agent 修改副本", basis=sub["filename"],
           result=f"{sub['task_codes']}：{CONTRIB}（原負責人：{orig['author'] if orig else '未知'}）", stage=stage)


def change_summary(pid, stage, sid):
    """採用修改副本後，給原負責人的修改摘要：改了哪裡、為什麼改、還有什麼待補。可以直接貼到 LINE，不呼叫模型。"""
    sub = db.get_submission(sid)
    rev = json.loads(sub["revision"] or "{}")
    orig = db.get_submission(rev.get("from")) if rev.get("from") else None
    author = orig["author"] if orig and orig["author"] and "Agent" not in orig["author"] else ""
    tasks = ra.task_map(pid, stage, sub["filename"])
    edits = [e for r in rev.get("rounds", []) for e in r["edits"] if e["狀態"] in ("已套用", "改成待補")]
    out = [f"{author + ' ' if author else ''}你好，你負責的「{orig['filename'] if orig else sub['filename']}」"
           f"（第 {rev.get('from_version', '?')} 版），我用 Agent 協助調整了一些地方，想請你看一下：", ""]
    if rev.get("early_reason"):
        out += [f"先說明一下為什麼由我先改：{rev['early_reason']}", ""]
    for code in dict.fromkeys(e.get("任務") for e in edits):
        t = tasks.get(code)
        out.append(f"【{t['name']}】" if code == ra.QUICK else f"【{code} {t['name'] if t else ''}】")
        for n, e in enumerate([e for e in edits if e.get("任務") == code], 1):
            if e["狀態"] == "改成待補":
                out.append(f"{n}. 還需要補：{e.get('標準', '')}（Agent 找不到可以引用的資料，所以留了待補標記）")
                continue
            how = "改成" if e["方式"] == "取代" else "後面補上"
            out.append(f"{n}. 原文「{_flat(e['原文'])[:40]}」{how}「{_flat(e['修改後'])[:80]}」")
            if e.get("說明"):
                out.append(f"   原因：{e['說明']}")
            srcs = [s.get("檔案", "") for s in e.get("來源核對") or []]
            if srcs:
                out.append(f"   資料來源：{'、'.join(srcs)}")
        out.append("")
    out.append("你的原檔沒有被改動，修改過的檔案我另外存了一份，新增的文字用黃色標示。"
               "如果有不同意或改錯的地方，直接跟我說，我們再調整。看過沒問題的話回我一聲，謝謝！")
    text = "\n".join(out).replace("；", "，")
    return text


def confirm_by_author(pid, stage, sid, confirmed=True):
    """原負責人看過修改摘要並同意，記進貢獻紀錄。"""
    sub = db.get_submission(sid)
    rev = json.loads(sub["revision"] or "{}")
    rev["author_confirmed"] = db.now() if confirmed else None
    db.update_submission(sid, revision=json.dumps(rev, ensure_ascii=False))
    db.log(pid, "組長", "原負責人確認修改內容" if confirmed else "取消原負責人確認", basis=sub["filename"], stage=stage)
