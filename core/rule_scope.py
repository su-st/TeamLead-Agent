"""Explicit, versioned opt-in for teacher rules. No implicit cross-course membership."""
import json
from datetime import date
import db
from core import confirmations
from core.tx import RuleViolation, StaleWrite, transaction

PREFIX = "scope:v1:"

def decode(value):
    if not isinstance(value,str) or not value.startswith(PREFIX):
        return None
    try:
        result=json.loads(value[len(PREFIX):])
        return result if isinstance(result,dict) else {}
    except ValueError:
        return {}

def matches(value, project, today=None):
    scope=decode(value)
    if scope is None:
        return bool(project["teacher"]) and value==project["teacher"]
    day=(today or date.today()).isoformat()
    return (bool(scope.get("teacher")) and project["teacher"]==scope["teacher"]
            and scope.get("from","")<=day<=scope.get("until","")
            and str(project["id"]) in scope.get("courses",{})
            and scope["courses"][str(project["id"])]==project["course"]
            and scope.get("terms",{}).get(str(project["id"]))==(project.get("term_label") or None))

def _validate(c,p):
    r=c.execute("SELECT * FROM rules WHERE id=?",(p["rid"],)).fetchone()
    v=c.execute("SELECT MAX(version_no) FROM rule_versions WHERE rule_id=?",(p["rid"],)).fetchone()[0]
    if not r or v!=p["version_no"]:
        raise StaleWrite("規則版本已變更，請重新開啟。")
    if r["status"]!="採用" or r["project_id"]!=p["pid"]:
        raise RuleViolation("只能調整已採用且有來源專題的規則。")
    scope=p["scope"]
    if scope["until"]<date.today().isoformat():
        raise RuleViolation("適用期間已過。")
    for key,name in scope["courses"].items():
        proj=c.execute("SELECT course,teacher,term_label FROM projects WHERE id=?",(int(key),)).fetchone()
        if not proj or proj["course"]!=name or proj["teacher"]!=scope["teacher"] or (proj["term_label"] or None)!=scope.get("terms",{}).get(key):
            raise StaleWrite("授課老師、課程或學期已變更，請重新選擇。")

def _check(p):
    with transaction() as c:
        _validate(c,p)

def request(rid,version_no,projects,term,start,end,form,reason):
    try:
        if date.fromisoformat(start)>date.fromisoformat(end):
            raise ValueError
    except ValueError:
        raise RuleViolation("請指定有效的學期起訖日。") from None
    rows=db.query("SELECT project_id,content FROM rules WHERE id=?",(rid,))
    if not rows or not rows[0]["project_id"]:
        raise RuleViolation("缺少規則來源專題。")
    pid=rows[0]["project_id"]
    src=db.get_project(pid)
    if not src or not (src["teacher"] or "").strip():
        raise RuleViolation("先確認來源專題的授課老師。")
    courses={}
    terms={}
    for key in sorted(set([pid,*projects])):
        project=db.get_project(key)
        if not project or project["teacher"]!=src["teacher"] or not project["course"]:
            raise RuleViolation("目標必須是已確認的同一位老師及已知課程。")
        label=project.get("term_label") or None
        if label and label!=term:
            raise RuleViolation("已設定學期的專題必須符合本次適用學期。")
        terms[str(key)]=label
        courses[str(key)]=project["course"]
    scope={"teacher":src["teacher"],"courses":courses,"terms":terms,"term":term,"from":start,"until":end,"reason":reason}
    p=dict(rid=rid,version_no=version_no,pid=pid,scope=scope,form=form)
    _check(p)
    import hashlib
    signature=hashlib.sha256(json.dumps(p,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    last=db.query("SELECT MAX(id) n FROM confirmations WHERE action='rule.scope' AND project_id=? AND status<>'待確認'",(pid,))[0]["n"]
    return confirmations.request("rule.scope",f"調整 R{rid} 第 {version_no} 版適用範圍：{rows[0]['content'][:64]}",p,
        project_id=pid,source_entry="系統",replace_pending=False,dedup_key=f"rule.scope:{signature}:{last}",
        impact=[f"{src['teacher']}／{term}／{form}，{start} 至 {end}",
                "僅限 "+ "、".join(f"#{k} {v}（{terms[k] or '專題未設學期，依本次確認期間'}）" for k,v in courses.items()),reason,
                "未列專題不適用。僅為參考規則，不會變更新課程正式要求或既有驗收。"])

def _apply(p,by):
    from core import rule_history
    with transaction() as c:
        confirmations.guard(c)
        _validate(c,p)
        c.execute("UPDATE rules SET layer='老師',scope_value=?,form=?,confirmed_by=?,updated_at=? WHERE id=?",
                  (PREFIX+json.dumps(p["scope"],ensure_ascii=False,sort_keys=True),p["form"],by,db.now(),p["rid"]))
        vid=rule_history.record(c,p["rid"],"修改",by)
        return {"rule_id":p["rid"],"rule_version_id":vid}

def _done(p,record):
    row=db.query("SELECT snapshot FROM rule_versions WHERE rule_id=? AND version_no=? AND change='修改'",
                 (p["rid"],p["version_no"]+1))
    if not row:return False
    snap=json.loads(row[0]["snapshot"])
    return snap["form"]==p["form"] and decode(snap["scope_value"])==p["scope"]

confirmations.register("rule.scope",label="確認適用範圍",check=_check,execute=_apply,done=_done)
