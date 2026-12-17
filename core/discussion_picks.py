"""Approved discussion excerpts are local evidence, never reclassified as external course documents."""
import json

import db
from core import confirmations, evidence_review, jobs, requirement_changes as rc
from core.tx import RuleViolation, StaleWrite, read, transaction

ACTION = "discussion.pick"


def snapshot(c,pid,jid):
    from core import specialists as sp
    job=jobs.get(jid)
    if not job or job["project_id"]!=pid or job["kind"]!=sp.DISCUSS or job["status"]!="完成":
        raise RuleViolation("請選擇本專題已完成的討論擷取。")
    doc=sp._fresh(pid,sp.DISCUSS,job["payload"])
    options=[]
    for index,item in enumerate(job["result"]["items"][:40]):
        hits=evidence_review.locate(item.get("原文"),[dict(id=doc["id"],name=doc["filename"],text=doc["text"])])
        options.append(dict(index=index,content=item["內容"],quote=item["原文"],
                            position=hits[0] if len(hits)==1 else None))
    nodes=rc.graph(c,pid)
    graph=rc.digest(nodes)
    head=c.execute("SELECT value FROM meta WHERE key=?",(f"discussion:{pid}:{doc['id']}",)).fetchone()
    prior=json.loads(head[0]) if head else {}
    previous=prior.get("confirmation")
    return dict(doc=doc["id"],options=options,previous=previous,
                selected=prior.get("indices",[]),anchor=prior.get("anchor"),
                token=rc.digest([job["payload"]["stamp"],options,graph,previous]),
                targets=[[k,n["stage"]+" · "+k+" "+n["label"]] for k,n in nodes.items()])


def preview(pid,jid):
    with read() as c:
        return snapshot(c,pid,jid)


def propose(pid,jid,indices,anchor,token):
    view=preview(pid,jid)
    if token!=view["token"]:
        raise StaleWrite("討論、採用紀錄或目標任務版本已變更。")
    if not isinstance(indices,list) or len(indices)>40 or any(type(i)!=int or not 0<=i<len(view["options"]) for i in indices):
        raise RuleViolation("段落編號不符。")
    if len(set(indices))!=len(indices) or (not indices and not view["previous"]):
        raise RuleViolation("請勾選不重複的段落。")
    if anchor and (not indices or anchor not in dict(view["targets"])):
        raise RuleViolation("請指定本專題有效的影響起點。")
    rows=[view["options"][i] for i in sorted(indices)]
    if any(not x["position"] for x in rows):
        raise RuleViolation("僅能採用唯一逐字定位的引文。")
    p=dict(pid=pid,jid=jid,doc=view["doc"],token=token,indices=sorted(indices),anchor=anchor,
           previous=view["previous"],scope={"doc":view["doc"]})
    key=ACTION+":"+rc.digest(p)
    impact=["限本機採用為討論依據，取代上一組選擇。保留原文，不改動正式任務或驗收。",
            "影響起點 · "+dict(view["targets"]).get(anchor,"未指定")]
    impact.extend(f"第 {x['index']+1} 段 · {x['content']} ｜ 原文「{x['quote']}」" for x in rows)
    label=f"採用 {len(rows)} 段" if rows else "撤回上次採用"
    cid=confirmations.request(ACTION,f"討論文件 #{view['doc']} · {label}",p,project_id=pid,job_id=jid,
                              source_entry="任務頁",impact=impact,dedup_key=key)
    return dict(confirmation_id=cid)


def check(p):
    if preview(p["pid"],p["jid"])["token"]!=p["token"]:
        raise StaleWrite("來源或關聯已更新，請重新選擇。")


def execute(p,by):
    with transaction() as c:
        confirmations.guard(c)
        view=snapshot(c,p["pid"],p["jid"])
        if view["token"]!=p["token"]:
            raise StaleWrite("採用內容已更新。")
        hits={p["anchor"]} if p["anchor"] else set()
        nodes=rc.graph(c,p["pid"])
        rc.propagate(nodes,hits)
        cid=c.execute("SELECT id FROM confirmations WHERE dedup_key=? AND status='核准'",
                      (ACTION+":"+rc.digest(p),)).fetchone()
        if not cid:
            raise RuleViolation("缺少採用確認。")
        c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
                  (f"discussion:{p['pid']}:{p['doc']}",json.dumps(dict(confirmation=cid[0],indices=p["indices"],anchor=p["anchor"]))))
        return dict(excerpts=[view["options"][i] for i in p["indices"]],
                    affected=[dict(key=k,stage=nodes[k]["stage"],version=nodes[k]["version"])
                              for k in sorted(hits)])


def done(p,record):
    rows=db.query("SELECT value FROM meta WHERE key=?",(f"discussion:{p['pid']}:{p['doc']}",))
    return bool(rows and json.loads(rows[0]["value"])["confirmation"]==record["id"])


confirmations.register(ACTION,done=done,label="討論逐段採用",check=check,execute=execute,idempotent=True)
