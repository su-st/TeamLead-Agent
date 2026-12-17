"""討論資料：組長和 AI 或組員討論出來的文件。Agent 找出裡面老師說過的要求，附原文並由程式核對，組長確認後另存成作業要求。
整份文件仍當補充參考，製作 Agent 也可以引用裡面的資料。"""
import json

import db
from core import gate
import llm
import skills
from agents import review_agent as ra
from llm import LLMError, generate_json, main_model

TYPE = "討論資料"
SOURCE = "討論資料整理"
MAX_CHARS = 60000


def state(doc_id):
    return json.loads(db.get_meta(f"discuss:{doc_id}") or "null")


def extract(pid, doc_id):
    """找出老師的要求。原文核對不到的不列出。"""
    d = db.get_document(doc_id)
    text = d["text"] or ""
    if not text.strip():
        raise LLMError("這份文件讀不到文字。")
    prompt = f"【討論資料：{d['filename']}】\n{text[:MAX_CHARS]}"
    system, skill = skills.system_for("discussion-extract", project_id=pid)
    out = gate.call_json("整理討論資料", prompt, model=main_model(), system=system, project_id=pid, task="discussion_extract")
    corpus = ra.normalize(text)
    items, dropped = [], 0
    for x in out.get("老師要求", []) or []:
        if not isinstance(x, dict) or not str(x.get("內容", "")).strip():
            continue
        quote = str(x.get("原文", "")).strip()
        score, nums_ok = ra.quote_score(quote, corpus) if quote else (None, True)
        if score is None or score < ra.FOUND or not nums_ok:
            dropped += 1  # 原文在文件裡找不到，可能是 Agent 自己寫的，不列出
            continue
        items.append({"內容": str(x["內容"]).strip().replace("；", "，"), "原文": quote,
                      "類別": x.get("類別") if x.get("類別") in ("作業要求", "老師回饋") else "作業要求",
                      "判斷依據": str(x.get("判斷依據", "")),
                      "確定程度": "明確" if x.get("確定程度") == "明確" else "推測"})
    data = {"items": items, "dropped": dropped, "note": str(out.get("說明", "")), "at": db.now(),
            "model": llm.last_model, "adopted": None}
    old = state(doc_id)
    if old and old.get("adopted") is not None:
        data["adopted_before"] = old["adopted"]
    db.set_meta(f"discuss:{doc_id}", json.dumps(data, ensure_ascii=False))
    db.log(pid, "主控Agent", "從討論資料找出老師的要求", basis=f"Skill：{skill}，{d['filename']}",
           result=f"找到 {len(items)} 條" + (f"，{dropped} 條原文核對不到沒有列出" if dropped else "") + f"（模型：{llm.last_model}）",
           stage=d["stage"])
    return data


def derived_doc(pid, doc_id):
    return next((x for x in db.list_documents(pid) if x["source"] == SOURCE and x["source_key"] == f"discuss:{doc_id}"), None)


def adopt(pid, doc_id, picks):
    """組長勾選的要求另存成一份作業要求文件。picks 是 items 的索引。"""
    d = db.get_document(doc_id)
    data = state(doc_id)
    chosen = [data["items"][i] for i in picks if 0 <= i < len(data["items"])]
    old = derived_doc(pid, doc_id)
    if old:
        db.execute("DELETE FROM documents WHERE id=?", (old["id"],))
    if chosen:
        lines = [f"從《{d['filename']}》整理的老師要求（Agent 找出、組長確認）", ""]
        for x in chosen:
            lines.append(f"- 【{x['類別']}】{x['內容']}")
            lines.append(f"  原文：「{x['原文']}」")
        text = "\n".join(lines)
        types = ["作業要求"] + (["老師回饋"] if any(x["類別"] == "老師回饋" for x in chosen) else [])
        db.add_document(pid, d["stage"], db.TYPE_SEP.join(types), f"老師要求_整理自{d['filename'].rsplit('.', 1)[0]}.txt",
                        text.encode("utf-8"), text, source=SOURCE, source_key=f"discuss:{doc_id}")
    data["adopted"] = sorted(picks)
    db.set_meta(f"discuss:{doc_id}", json.dumps(data, ensure_ascii=False))
    db.log(pid, "組長", "採用討論資料裡的老師要求", basis=d["filename"],
           result=f"採用 {len(chosen)} 條，共 {len(data['items'])} 條", stage=d["stage"])
    return len(chosen)
