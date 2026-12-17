"""Read-only review of scoped material; no legacy auto-fix or implicit rule adoption."""
from collections import Counter
import re

import db
import llm
import skills
from agents import review_agent, style_agent
from core import gate
from core.tx import RuleViolation


def documents(pid, stage, types):
    return [dict(id=r["id"],name=r["filename"],text=r["text"])
            for r in db.list_documents(pid,stage)
            if set(db.doc_types(r)) and set(db.doc_types(r))<=types and (r["text"] or "").strip()]


def goal_inputs(pid,stage):
    docs=documents(pid,stage,{"作業要求","評分標準","範本","老師回饋"})
    goals=db.list_goals(pid,stage)
    if not docs or not goals:
        raise RuleViolation("目標審查需要本階段目標與純課程要求、範本、評分標準或回饋。")
    if sum(len(x["text"]) for x in docs)+len(review_agent._goal_text(goals))>review_agent.review_budget():
        raise RuleViolation("要求與目標超出審查範圍，請先分段核對。")
    return dict(goals=goals,docs=docs)


def locate(quote, docs):
    """Conservative exact matching. Do not accept part of a larger numeric token."""
    if not isinstance(quote,str) or len(review_agent.normalize(quote))<6 or len(quote)>1500:
        return []
    positions=[]
    for doc in docs:
        for hit in re.finditer(re.escape(quote),doc["text"]):
            start,end=hit.span()
            if (quote[0].isdigit() and start and doc["text"][start-1] in "0123456789.,") or (
                    quote[-1].isdigit() and end<len(doc["text"]) and doc["text"][end] in "0123456789.,"):
                continue
            positions.append(dict(document_id=doc["id"],name=doc["name"],start=start,end=end))
            if len(positions)>1:
                return positions
    return positions


def review_material(pid,data):
    docs=data["docs"]
    prompt="\n".join(f"【文件 #{d['id']}】\n{d['text']}" for d in docs)
    prompt+="\n【主控 Agent 整理的目標清單】\n"+review_agent._goal_text(data["goals"])
    system,skill=skills.system_for("goal-check",project_id=pid)
    return prompt,system,skill,[f"document:{d['id']}" for d in docs]


def review(ctx,pid,data):
    docs=data["docs"]
    prompt,system,skill,refs=review_material(pid,data)
    response,mock=gate.send_json("檢查目標",prompt,system=system,model=llm.review_model(),task="check_goals",
                                 project_id=pid,job_id=ctx.job_id,sources=refs)
    if mock != ctx.payload["mock"] or not isinstance(response,dict) or not any(k in response for k in review_agent.CHECK_KINDS):
        raise RuleViolation("無可核對的目標審查結果。")
    issues=[]
    for kind in review_agent.CHECK_KINDS:
        entries=response.get(kind,[])
        if not isinstance(entries,list) or len(entries)>40:
            raise RuleViolation("審查項目格式或數量不符。")
        for item in entries:
            if not isinstance(item,dict):
                raise RuleViolation("審查項目格式錯誤。")
            evidence=[]
            for field in (("原文A","原文B") if kind=="文件之間說法不同" else ("原文",)):
                quote=item.get(field)
                hits=locate(quote,docs)
                evidence.append(dict(quote=str(quote or "")[:1500],hits=hits,
                                     label="唯一逐字相符" if len(hits)==1 else "多處相符" if hits else "無法定位"))
            code=item.get("目標")
            index=next((n for n in range(len(data["goals"])) if code==f"G{n+1}"),None)
            linked=index is not None or (not code and kind in ("可能漏掉的要求","文件之間說法不同"))
            verified=linked and all(len(e["hits"])==1 for e in evidence)
            if verified and len(evidence)==2:
                verified=len({e["hits"][0]["document_id"] for e in evidence})==2
            fields={k:v[:1000] for k,v in item.items() if k in (
                "目標","問題","要求","事項","建議目標","建議驗收標準","建議來源","建議依據") and isinstance(v,str)}
            issues.append(dict(kind=kind,fields=fields,evidence=evidence,located=verified,
                               goal_id=data["goals"][index]["id"] if index is not None else None))
    return dict(issues=issues,unresolved=sum(not i["located"] for i in issues),skill=str(skill),
                call_id=gate.last_call_id(),sources=[d["id"] for d in docs])


def learn_material(pid,source):
    pairs=[]
    """Reuse writing-style skill. Keep draft rules within the job until explicit review."""
    if "feedback" in source:
        docs=source["feedback"]
        material="【這次的資料】老師回饋\n"+"\n".join(
            f"【老師回饋：文件{d['id']}（本階段）】\n{d['text']}" for d in docs)
        refs=[f"document:{d['id']}" for d in docs]
    else:
        old,new=source["old"],source["new"]
        pairs=style_agent.diff_pairs(old["text"],new["text"])
        if not pairs or len(pairs)>style_agent.MAX_DIFF_PAIRS:
            raise RuleViolation("沒有可用文字差異，或差異超過單次核對上限。")
        material=f"【這次的資料】修改比對\n【原稿：版本{old['id']}】【修改版：版本{new['id']}】\n"
        material+="\n".join(f"修改前：{a}\n修改後：{b}" for a,b in pairs)
        docs=[new]
        refs=[f"version:{d['id']}" for d in (old,new)]
    if len(material)>style_agent.MAX_CHARS:
        raise RuleViolation("素材過長，未截斷或送出。")
    system,skill=skills.system_for("writing-style",project_id=pid)
    return material,system,skill,refs,docs,pairs


def learn(ctx,pid,source):
    material,system,skill,refs,docs,pairs=learn_material(pid,source)
    out,mock=gate.send_json("歸納寫作規則",material,system=system,model=llm.main_model(),task="style_learn",
                            project_id=pid,job_id=ctx.job_id,sources=refs)
    if mock != ctx.payload["mock"] or not isinstance(out,dict) or not isinstance(out.get("規則"),list) or len(out["規則"])>40:
        raise RuleViolation("規則回覆格式不符。")
    candidates=[]
    for x in out["規則"]:
        if not isinstance(x,dict):
            continue
        text,quote=x.get("內容"),x.get("例句")
        hits=locate(quote,docs)
        if not isinstance(text,str) or not 1<=len(text.strip())<=300 or len(hits)!=1:
            continue
        if "old" in source:
            before=x.get("修改前")
            if not isinstance(before,str) or not before.strip() or not any(
                    before in a and quote in b for a,b in pairs):
                continue
        candidates.append(dict(content=text.strip(),quote=quote,ref=refs[-1] if "old" in source else
                          "document:"+str(hits[0]["document_id"]),offset=hits[0]["start"]))
    return dict(candidates=candidates,excluded=len(out["規則"])-len(candidates),sources=refs,
                skill=str(skill),call_id=gate.last_call_id())


def schedule(tasks):
    """Only a formal completion releases a prerequisite. The order assumes no worker capacity."""
    unique=Counter(t["code"] for t in tasks)
    if any(not code or count!=1 for code,count in unique.items()):
        raise RuleViolation("任務代號缺漏或重複，無法判斷相依。")
    active={t["code"]:t for t in tasks if not t["done"]}
    blockers={k:set(db.split_refs(t["depends_on"])) for k,t in active.items()}
    risks=[]
    for k,deps in blockers.items():
        for dep in sorted(deps):
            if dep not in unique:
                risks.append(f"{k} 找不到前置 {dep}")
            elif dep in active and active[dep]["due_date"] and active[k]["due_date"] and active[dep]["due_date"]>active[k]["due_date"]:
                risks.append(f"{k} 截止早於前置 {dep}")
        deps.difference_update(unique.keys()-active.keys())
    layers=[]
    while blockers:
        ready=sorted((k for k,v in blockers.items() if not v),key=lambda k:(active[k]["due_date"] or "9999",k))
        if not ready:
            break
        layers.append(ready)
        for k in ready:
            del blockers[k]
        for deps in blockers.values():
            deps.difference_update(ready)
    return {"可先安排":layers[0] if layers else [],"後續層次":layers[1:],
            "相依待釐清":{k:sorted(v) for k,v in blockers.items()},"截止風險":risks}
