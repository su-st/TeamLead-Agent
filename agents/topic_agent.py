"""題目建議：讀課程要求，提出候選題目方向，或檢查組長自己定的題目。題目由組長確認後才填入。"""
import json

import db
from core import gate
import llm
import skills
from agents.main_agent import collect_materials
from llm import LLMError, generate_json, main_model

REQ_CHARS = 40000


def _materials(pid, stage):
    m = collect_materials(pid, stage)
    if not m["requirements"] and not m["rubric"]:
        raise LLMError(f"{stage}還沒有作業要求或評分標準，Agent 不知道題目要符合什麼。請先到專題設定上傳。")
    p = db.get_project(pid)
    text = (f"【課程】{p['course']}　【老師】{p['teacher'] or '未填'}　【個人或小組】{p['kind']}　【階段】{stage}\n\n"
            f"【作業要求與範本】\n{m['requirements'] or '（無）'}\n\n【評分標準】\n{m['rubric'] or '（無）'}\n")
    if m.get("others"):
        text += f"\n【其他補充資料（不是作業要求本身）】\n{m['others']}\n"
    return text[:REQ_CHARS]


def suggest(pid, stage, feedback=""):
    """提出 3 個候選題目。feedback 是組長對上一次建議的意見。"""
    prompt = "【提出候選題目】\n" + _materials(pid, stage)
    old = json.loads((db.get_stage(pid, stage) or {}).get("topic_candidates") or "null")
    if feedback:
        if old:
            prompt += "\n【上一次提出的題目】\n" + "\n".join(f"- {c['題目']}" for c in old.get("候選題目", []))
        prompt += f"\n【組長的意見，請依此調整】\n{feedback}\n"
    system, skill = skills.system_for("topic-suggest", project_id=pid)
    print(f"題目建議：" + ("（模擬模式，不會送出）準備" if gate.is_mock() else "") + f"送出約 {len(prompt) + len(system)} 字給模型")
    out = gate.call_json("題目方向建議", prompt, model=main_model(), system=system, project_id=pid, task="topic_suggest")
    cands = []
    for x in out.get("候選題目", []) or []:
        if isinstance(x, dict) and str(x.get("題目", "")).strip():
            cands.append({"題目": str(x["題目"]).strip(), "說明": str(x.get("說明", "")), "理由": str(x.get("理由", "")),
                          "對應": [str(v) for v in x.get("對應") or []], "可能的難處": [str(v) for v in x.get("可能的難處") or []]})
    if not cands:
        raise LLMError("模型沒有提出題目，請再試一次。")
    data = {"候選題目": cands, "需要組長確認的事": [str(v) for v in out.get("需要組長確認的事") or []],
            "整體說明": str(out.get("整體說明", "")), "feedback": feedback, "at": db.now()}
    db.update_stage(pid, stage, topic_candidates=json.dumps(data, ensure_ascii=False))
    db.log(pid, "主控Agent", "提出題目方向" + ("（依組長意見重新提出）" if feedback else ""),
           basis=f"Skill：{skill}，作業要求與評分標準", result="、".join(c["題目"] for c in cands) + f"（模型：{llm.last_model}）",
           stage=stage)
    return data


def check(pid, stage, topic, note=""):
    """檢查組長自己定的題目：可以涵蓋哪些評分標準、哪些比較難做到。只提醒，不改題目。"""
    if not topic.strip():
        raise LLMError("請先填寫題目。")
    prompt = (f"【檢查題目】\n【組長的題目】{topic.strip()}\n【題目說明】{note.strip() or '（沒有）'}\n\n" + _materials(pid, stage))
    system, skill = skills.system_for("topic-suggest", project_id=pid)
    out = gate.call_json("題目檢查", prompt, model=main_model(), system=system, project_id=pid, task="topic_check")
    data = {"topic": topic.strip(), "note": note.strip(),
            "可以涵蓋": [x for x in out.get("可以涵蓋") or [] if isinstance(x, dict)],
            "可能較難": [x for x in out.get("可能較難") or [] if isinstance(x, dict)],
            "整體說明": str(out.get("整體說明", "")), "at": db.now()}
    db.update_stage(pid, stage, topic_check=json.dumps(data, ensure_ascii=False))
    db.log(pid, "主控Agent", "檢查組長的題目", basis=f"Skill：{skill}", stage=stage,
           result=f"{topic.strip()}：可以涵蓋 {len(data['可以涵蓋'])} 項，可能較難 {len(data['可能較難'])} 項（模型：{llm.last_model}）")
    return data


def risks_of_candidate(c):
    return [f"{h}" for h in c.get("可能的難處", [])]


def risks_of_check(data):
    return [f"{x.get('標準', '')}：{x.get('原因', '')}" for x in data.get("可能較難", [])]
