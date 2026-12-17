"""Local review of two course sources. Approvals record judgments only."""
import hashlib
import json
import re
from difflib import SequenceMatcher

import db
from core import confirmations, gate
from core.tx import read, transaction, RuleViolation, StaleWrite

ACTION = "requirements.review"
RULES = {
    "禁止或豁免": r"不得|禁止|不可|不准|免交|無需|不必|不用|取消",
    "強制性": r"必須|應當|務必|需|須|必交|得分|扣分|建議|選填|可選",
    "截止與排程": r"截止|以前|前繳|繳交|期限|延期|\d+[月日]|週[一二三四五六日]",
    "數量與評分": r"至少|至多|不得超過|不少於|不超過|\d+(?:\.\d+)?\s*(?:%|％|分|頁|人|次|項|字|篇|份|組)?",
    "成果形式": r"報告|簡報|影片|程式|原始碼|圖表|附件|PDF|PPTX?|DOCX?|ZIP",
}


def digest(value):
    raw=json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(",",":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def source(c,pid,did):
    r=c.execute("SELECT * FROM documents WHERE project_id=? AND id=?",(pid,did)).fetchone()
    if not r or not db.doc_types(r) or not set(db.doc_types(r))<=gate.COURSE_TYPES or not (r["text"] or "").strip():
        raise RuleViolation("請選取同專題且文字可讀的課程文件。")
    return dict(id=did,stage=r["stage"],fingerprint=digest([r[k] for k in
        ("doc_type","text","sha","uploaded_at","source","source_key","page_range","filename")])), r["text"]


def meaning(previous,current):
    """Conservative, single-clause cues only. No presumed compliance."""
    if not previous or not current or "\n" in previous+current:
        return []
    result=[]
    quantity=re.compile(r"(至少|不少於|不低於|至多|不超過|不得超過)\s*([0-9]{1,8})\s*(頁|人|次|項|字|篇|份|組)")
    a,b=quantity.findall(previous),quantity.findall(current)
    if len(a)==len(b)==1 and a[0][2]==b[0][2] and quantity.sub("",previous)==quantity.sub("",current):
        low={"至少","不少於","不低於"}
        floor=a[0][0] in low
        if floor==(b[0][0] in low):
            x,y=int(a[0][1]),int(b[0][1])
            if x!=y:
                effect="門檻提高" if (y>x)==floor else "門檻降低"
                result.append(("下限" if floor else "上限")+f" {x} → {y} {a[0][2]} · {effect}")
    modality=re.compile(r"不必|無需|必須|不得|禁止|建議|可以")
    left,right=modality.findall(previous),modality.findall(current)
    if len(left)==len(right)==1 and left!=right and modality.sub("",previous)==modality.sub("",current):
        result.append("義務用語 "+left[0]+" → "+right[0]+"，請確認例外與適用範圍")
    return result


def changes(old,new):
    left,right=old.splitlines(),new.splitlines()
    if max(len(left),len(right))>1500 or len(old)+len(new)>200000:
        raise RuleViolation("來源過長，請拆成獨立的課程章節再確認。")
    output=[]
    for tag,a,b,x,y in SequenceMatcher(None,left,right,autojunk=False).get_opcodes():
        if tag=="equal":
            continue
        previous,current="\n".join(left[a:b]),"\n".join(right[x:y])
        kinds=[name for name,pattern in RULES.items()
               if re.findall(pattern,previous,re.I)!=re.findall(pattern,current,re.I)]
        output.append(dict(kind=tag,old_lines=[a+1,b] if a<b else None,new_lines=[x+1,y] if x<y else None,
                           interpretation=meaning(previous,current),signals=kinds or ["文字異動，需判讀"],old=previous,new=current))
    if not output:
        raise RuleViolation("文字無變更，格式或圖表需人工核對。")
    return output


def graph(c,pid):
    nodes={}
    for kind,table,col in (("目標","goals","item"),("任務","tasks","name")):
        for r in c.execute(f"SELECT * FROM {table} WHERE project_id=? AND removed_at IS NULL ORDER BY id",(pid,)):
            key=kind+str(r["id"])
            nodes[key]=dict(key=key,stage=r["stage"],label=r[col],version=r["version_no"],
                            criteria=[r["criteria"]] if kind=="目標" and r["criteria"] else [],outputs=[],links=[])
    for r in c.execute("SELECT a.task_id,a.content FROM acceptance_criteria a JOIN tasks t ON t.id=a.task_id "
                       "WHERE t.project_id=? AND a.removed_at IS NULL ORDER BY a.id",(pid,)):
        key="任務"+str(r[0])
        if key in nodes:
            nodes[key]["criteria"].append(r[1])
    for r in c.execute("SELECT dt.task_id,d.id,d.name,MAX(v.version_no) FROM deliverable_tasks dt "
                       "JOIN tasks t ON dt.task_id=t.id JOIN deliverables d ON dt.deliverable_id=d.id "
                       "LEFT JOIN deliverable_versions v ON v.deliverable_id=d.id WHERE t.project_id=? "
                       "GROUP BY dt.task_id,d.id ORDER BY dt.task_id,d.id",(pid,)):
        key="任務"+str(r[0])
        if key in nodes:
            nodes[key]["outputs"].append(dict(id=r[1],name=r[2],version=r[3]))
    def link(a,b,why):
        if a in nodes and b in nodes:
            nodes[b]["links"].append([a,why])
    for r in c.execute("SELECT kind,from_id,to_id,mode FROM stage_links WHERE project_id=? ORDER BY id",(pid,)):
        link(r[0]+str(r[1]),r[0]+str(r[2]),r[3])
    for r in c.execute("SELECT goal_id,task_id FROM task_goal_links l JOIN tasks t ON t.id=l.task_id "
                       "WHERE t.project_id=? AND confirmed=1 ORDER BY goal_id,task_id",(pid,)):
        link("目標"+str(r[0]),"任務"+str(r[1]),"關聯目標")
    for r in c.execute("SELECT depends_on_id,task_id FROM task_dependencies l JOIN tasks t ON t.id=l.task_id "
                       "WHERE t.project_id=? ORDER BY depends_on_id,task_id",(pid,)):
        link("任務"+str(r[0]),"任務"+str(r[1]),"前置任務")
    return nodes


def propagate(nodes,hits):
    while True:
        before=len(hits)
        for key,n in nodes.items():
            for parent,why in n["links"]:
                if parent in hits:
                    hits.add(key)
                    reason=why+" ← "+parent
                    if reason not in n.setdefault("reasons",[]):
                        n["reasons"].append(reason)
        if len(hits)==before:
            break


def prior_links(c,pid,old):
    """Only an exact approved document revision can seed the next revision."""
    rows=c.execute("""SELECT id,payload FROM confirmations WHERE project_id=? AND action=?
        AND status='已執行' AND json_extract(payload,'$.new.id')=? ORDER BY id DESC""",
        (pid,ACTION,old["id"]))
    for row in rows:
        p=json.loads(row[1])
        if p["new"]==old:
            return row[0],p["judgments"]
    return None,{}


def snapshot(c,pid,old,new):
    if old==new:
        raise RuleViolation("須選擇兩份文件。")
    a,left=source(c,pid,old)
    b,right=source(c,pid,new)
    delta=changes(left,right)
    nodes=graph(c,pid)
    last,judgments=prior_links(c,pid,a)
    token=digest([a,b,nodes,last,judgments] if last else [a,b,nodes])
    text="\n".join(d[k] for d in delta for k in ("old","new"))
    hits=set()
    for key,n in nodes.items():
        n["reasons"]=[]
        if judgments.get(key) in ("需調整","待釐清"):
            hits.add(key)
            n["reasons"].append(f"前版人工判斷 #{last} · {judgments[key]}，本版需重新核對")
        if any(s and s.strip() and s.strip() in text for s in [n["label"],*n["criteria"],*(o["name"] for o in n["outputs"])]):
            hits.add(key)
            n["reasons"].append("異動文字包含名稱或標準")
    propagate(nodes,hits)
    return dict(old=a,new=b,token=token,changes=delta,nodes=list(nodes.values()))


def preview(pid,old,new):
    with read() as c:
        return snapshot(c,pid,old,new)


def propose(pid,old,new,token,judgments):
    x=preview(pid,old,new)
    if x["token"]!=token:
        raise StaleWrite("來源或影響關聯已改變，請重新分析。")
    if not judgments or any(k not in {n["key"] for n in x["nodes"]} or
                            v not in ("需調整","不影響","待釐清") for k,v in judgments.items()):
        raise RuleViolation("請指定有效項目與人工判斷。")
    versions={n["key"]:[n["stage"],n["version"]] for n in x["nodes"] if n["key"] in judgments}
    p=dict(pid=pid,old=x["old"],new=x["new"],token=token,judgments=judgments,versions=versions,scope=[old,new])
    key=ACTION+":"+digest(p)
    with read() as c:
        last=c.execute("SELECT id,status FROM confirmations WHERE action=? AND project_id=? AND dedup_key LIKE ? "
                       "ORDER BY id DESC LIMIT 1",(ACTION,pid,key+":%")).fetchone()
    if last and last["status"] in ("待確認","核准","已執行"):
        return {"confirmation_id":last[0]}
    impact=["只登記人工判斷，未選項目仍待核對。不修改任務、目標或驗收。"]
    impact.extend(f"{versions[k][0]} {k} v{versions[k][1]} · {v}" for k,v in judgments.items())
    cid=confirmations.request(ACTION,f"正式要求 #{old} → #{new} · 核對 {len(judgments)} 項",p,
          project_id=pid,source_entry="任務頁",impact=impact,dedup_key=key+":"+str(last[0] if last else 0))
    return {"confirmation_id":cid}


def verify(c,p):
    try:
        x=snapshot(c,p["pid"],p["old"]["id"],p["new"]["id"])
    except RuleViolation as e:
        raise StaleWrite("來源已失效，請重新分析。") from e
    if x["token"]!=p["token"]:
        raise StaleWrite("來源或關聯已變更，請重新分析。")


def check(p):
    with read() as c:
        verify(c,p)


def execute(p,by):
    with transaction() as c:
        confirmations.guard(c)
        verify(c,p)
        return {"token":p["token"],"count":len(p["judgments"])}


def history(pid,before=None):
    with read() as c:
        rows=c.execute("SELECT id,payload,status,decided_at,reason FROM confirmations "
                       "WHERE project_id=? AND action=? AND id<? ORDER BY id DESC LIMIT 21",
                       (pid,ACTION,before or 2**63-1)).fetchall()
        items=[]
        for r in rows[:20]:
            p=json.loads(r["payload"])
            items.append(dict(id=r["id"],status=r["status"],at=r["decided_at"],reason=r["reason"],
                          **{k:p[k] for k in ("old","new","judgments","versions","token")}))
        return dict(items=items,before=items[-1]["id"] if len(rows)>20 else None)


confirmations.register(ACTION,label="正式要求影響判斷",check=check,execute=execute,idempotent=True)
