"""One reviewed field change on a draft. Never finalizes a goal or a task."""
import hashlib

import db
from core import confirmations
from core.tx import RuleViolation, StaleWrite, transaction

FIELDS = {"目標":"item", "任務":"name", "負責人":"assignee"}


def snapshot(pid):
    p = db.get_project(pid)
    if not p:
        raise StaleWrite("專題已失效。")
    stage = p["current_stage"]
    st = db.get_stage(pid,stage)
    return dict(stage=stage,rev=st["rev"],goals=db.snapshot("goals",pid,stage),
                tasks=db.snapshot("tasks",pid,stage),
                members=[r["id"] for r in db.list_members(pid)])


def _check(p):
    pid,stage=p["pid"],p["base"]["stage"]
    if snapshot(pid)!=p["base"] or db.query("SELECT 1 FROM stage_freezes WHERE project_id=? AND stage=?",(pid,stage)):
        raise StaleWrite("專題、階段、名單或草案已變動，請重新提案。")
    st=db.get_stage(pid,stage)
    if st["tasks_confirmed_at"] or (p["field"]=="item" and st["goals_confirmed_at"]):
        raise StaleWrite("此項已定案，請先回到專題處理重新開放。")
    if p["field"]=="assignee":
        matches=[m for m in db.list_members(pid) if m["name"]==p["after"]]
        if len(matches)!=1 or matches[0]["id"]!=p["member"] or db.split_refs(p["after"])!=[p["after"]]:
            raise StaleWrite("請指定唯一在組成員。")


def propose(pid,base,args,cid,mid,key):
    label,code,value=(args.get(k) for k in ("欄位","代號","新值"))
    if (not base or not all(isinstance(x,str) and x.strip() for x in (label,code,value))
            or label not in FIELDS or len(value)>200 or not value.isprintable()):
        raise RuleViolation("請指定一個草案欄位、代號與明確的新值。")
    stage=base["stage"]
    if label=="目標":
        rows=[g for i,g in enumerate(db.list_goals(pid,stage),1) if code==f"G{i}"]
    else:
        rows=[t for t in db.list_tasks(pid,stage) if t["code"]==code]
    if len(rows)!=1:
        raise RuleViolation("代號必須對應到本階段唯一一項。")
    row=rows[0]
    field=FIELDS[label]
    after=value.strip()
    before=row[field] or ""
    if before==after:
        raise RuleViolation("新舊內容相同。")
    member=next((m["id"] for m in db.list_members(pid) if m["name"]==after),None) if label=="負責人" else None
    p=dict(scope={"stage":stage,"field":field,"id":row["id"]},pid=pid,base=base,field=field,
           before=before,after=after,member=member,key=key)
    _check(p)
    return confirmations.request("draft.edit",f"只修改{stage}草案 {code} {label}「{before or '未填'}」→「{after}」",
        p,project_id=pid,conversation_id=cid,message_id=mid,source_entry="對話",
        impact=["只修改此欄位，另須定案","改派將替換原負責人清單" if member else "請核對關聯與標準"],
        dedup_key=key)


def _marker(p):
    return "draft-edit:"+hashlib.sha256(p["key"].encode()).hexdigest()


def _execute(p,by):
    pid,stage,field=p["pid"],p["base"]["stage"],p["field"]
    with transaction() as c:
        confirmations.guard(c)
        _check(p)
        rid=p["scope"]["id"]
        if field=="item":
            goals=db.list_goals(pid,stage)
            for g in goals:
                if g["id"]==rid:
                    g["item"]=p["after"]
            db.replace_goals(pid,stage,goals,"待確認",by=by,connection=c)
        else:
            db.update_task(rid,by=by,connection=c,**{field:p["after"]})
        c.execute("INSERT INTO logs(project_id,stage,ts,actor,action,basis,result) VALUES (?,?,?,?,?,?,?)",
                  (pid,stage,db.now(),by,"對話修改草案",_marker(p),f"{field} #{rid}"))
    return {"id":rid,"field":field}


def _done(p,row):
    return bool(db.query("SELECT 1 FROM logs WHERE project_id=? AND basis=?",(p["pid"],_marker(p))))


confirmations.register("draft.edit",label="對話修改草案",check=_check,execute=_execute,done=_done,idempotent=True)
