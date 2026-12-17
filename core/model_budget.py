"""Bounded provider attempts. Each grant and its receipts survive restarts in v8 meta."""
import hashlib
from contextvars import ContextVar
import json
import re
import os
import uuid
from datetime import datetime, timedelta

import db
from core import confirmations, netguard
from core.tx import RuleViolation, StaleWrite, transaction, read

delegation_ticket = ContextVar("delegation_ticket",default=None)
review_ticket = ContextVar("review_ticket",default=None)
single_ticket = ContextVar("single_ticket",default=None)
PREFIX = "model-budget:v1:"
SAMPLE = "請只回覆合成測試代號 BLUE-27，不執行任何動作。"
PROBE = "單次合成串流"


def _read(c, key, default=None):
    row = c.execute("SELECT value FROM meta WHERE key=?", (PREFIX+key,)).fetchone()
    return json.loads(row[0]) if row else default


def _write(c, key, value):
    c.execute("INSERT INTO meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (PREFIX+key, json.dumps(value, ensure_ascii=False)))


def _head(c, pid):
    return _read(c, "project:"+str(pid), {"rev":0,"id":None})


def _scope(c, mode):
    if mode == "隔離演練":
        if not netguard.isolated():
            raise RuleViolation("演練只允許在隔離環境。")
        return "offline"
    if mode not in ("免費單次","免費專題") or netguard.isolated():
        raise RuleViolation("隔離環境不開放真實模型。")
    if os.environ.get("TEAMLEAD_ZERO_COST_CONFIRMED") != "1":
        raise RuleViolation("尚未在本次測試環境確認供應商帳戶禁止額外計費。")
    row = c.execute("SELECT value FROM meta WHERE key='model_service_profile'").fetchone()
    profile = json.loads(row[0]) if row else {}
    epoch=""
    if os.getenv("TEAMLEAD_UAT"):
        from core import station
        epoch=station.scope(profile.get("provider"),mode)
    if (not epoch and profile.get("provider") != "Gemini") or profile.get("tier") != "免費":
        raise RuleViolation("方案未知或無法核實費用上界。禁止付費傳輸。")
    permission = c.execute("SELECT id FROM permissions WHERE scope='model:external' AND resource='*' "
                           "AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?) ORDER BY id DESC LIMIT 1",
                           (db.now(),)).fetchone()
    if not permission:
        raise RuleViolation("模型外傳授權無效。")
    return epoch+str(permission[0])+":"+hashlib.sha256(row[0].encode()).hexdigest()


def _configured(p):
    import llm
    return (not llm.fallback_model() and p["model"]==llm.main_model() and
            (not p.get("review_model") or p.get("review_revoked") or p["review_model"]==llm.review_model()))


def _allowed_model(p, model):
    return (model==p["model"] or
            (p.get("review_model") and model==p["review_model"] and not p.get("review_revoked")))


def _review_count(p):
    return sum(1 for r in p["receipts"] if r.get("model",p["model"])==p.get("review_model"))


def _validate(c, p):
    if _head(c,p["pid"])["rev"] != p["rev"]:
        raise StaleWrite("額度已異動，請重新讀取。")
    if not c.execute("SELECT 1 FROM projects WHERE id=?", (p["pid"],)).fetchone():
        raise RuleViolation("找不到專題。")
    if p["deadline"] <= db.now() or p["scope_id"] != _scope(c,p["mode"]):
        raise RuleViolation("確認期限、服務方案或授權已變更。")
    if p["mode"] != "隔離演練":
        if not _configured(p):
            raise RuleViolation("主模型或審核模型與設定不符，或已啟用備援。")


def _check(p):
    with transaction() as c:
        _validate(c,p)


def request(pid, *, rev, mode, model, calls, limit, ceiling, minutes, review_model=None, review_calls=0, local_advice=False):
    for n,low,high in ((rev,0,2**31-1),(calls,1,100),(minutes,1,60),(limit,0,10**9),(ceiling,0,10**9)):
        if type(n) is not int or not low<=n<=high:
            raise RuleViolation("額度參數超出允許範圍。")
    if type(review_calls) is not int or not 0 <= review_calls <= calls:
        raise RuleViolation("審核模型上限不得超出共同次數。")
    if type(local_advice) is not bool or (local_advice and
            (os.getenv("TEAMLEAD_UAT")!="Ollama" or mode!="免費專題" or review_model or limit or ceiling)):
        raise RuleViolation("自主建議僅適用於本機零費用專題。")
    if review_model is not None:
        if (not isinstance(review_model,str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,80}",review_model)
                or review_model==model or mode=="免費單次" or not review_calls):
            raise RuleViolation("僅可另外指定不同的審核模型及正整數上限，單次驗證不得追加。")
    elif review_calls:
        raise RuleViolation("未指定審核模型。")
    if os.getenv("TEAMLEAD_UAT") and (review_model or calls>10 or minutes>(5 if mode=="免費單次" else 15)):
        raise RuleViolation("測試站限單模型，單次五分鐘，專題最多十次、十五分鐘。")
    if mode=="免費專題" and (ceiling or limit):
        raise RuleViolation("免費方案的額外費用必須為零。")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", model):
        raise RuleViolation("模型識別碼格式不正確。")
    if mode == "免費單次" and (calls != 1 or ceiling or limit):
        raise RuleViolation("單次合成測試限定一通、零額外費用。")
    if ceiling > limit or (limit and not ceiling):
        raise RuleViolation("單次上限必須在總上限內，非零總額須指定單次上限。")
    with transaction() as c:
        identity = _scope(c,mode)
        current=_head(c,pid)
        if current["id"]:
            old=_read(c,current["id"])
            if not old["closed"] and old["expires"]>db.now():
                raise RuleViolation("已有有效額度，請先停用再建立新案。")
        last = c.execute("SELECT MAX(id) FROM confirmations WHERE project_id=? AND action='model.budget' "
                         "AND status<>'待確認'", (pid,)).fetchone()[0]
    spec = dict(pid=pid,rev=rev,mode=mode,model=model,calls=calls,limit=limit,ceiling=ceiling,
                minutes=minutes,scope_id=identity)
    if local_advice:
        spec["local_advice"]=True
    if review_model:
        spec.update(review_model=review_model, review_calls=review_calls)
    key=hashlib.sha256(json.dumps([spec,last],sort_keys=True).encode()).hexdigest()
    payload=dict(spec,id=uuid.uuid4().hex,deadline=(datetime.now()+timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"))
    _check(payload)
    return {"confirmation_id":confirmations.request("model.budget",f"{mode} · 專題 #{pid} · {model}",payload,
        project_id=pid,source_entry="系統",dedup_key="model.budget:"+key,expires_at=payload["deadline"],
        impact=(["允許本機自主檢查題目與說明、分析本階段任務名稱、期限、相依、進度及工作量。不含文件與成果，不修改資料，共用次數。"] if local_advice else [])+[f"核准後 {minutes} 分鐘內最多 {calls} 次。每次最多 {ceiling}，總上限 {limit}（模擬美元微單位）。",
                (f"另授權審核模型 {review_model} 最多 {review_calls} 次，與主模型共用上述次數和金額。每次重試均計入。" if review_model else "不含其他模型。"),
                "替代該專題前案，歷史預留不清除。未核實費率時禁止付費。",
                "僅本機演練，不會發送。" if mode=="隔離演練" else ("只允許單次合成串流。核准本身不發送。" if mode=="免費單次" else "允許本專題的模型工作，包括背景工作與重試。請先確認帳號未開通計費。")] )}


def _apply(p,by):
    with transaction() as c:
        confirmations.guard(c)
        _validate(c,p)
        old=_head(c,p["pid"])["id"]
        if old:
            prior=_read(c,old)
            prior["closed"]=db.now()
            _write(c,old,prior)
        plan=dict(p,opened=db.now(),closed=None,previous=old,receipts=[],
                  expires=(datetime.now()+timedelta(minutes=p["minutes"])).strftime("%Y-%m-%d %H:%M:%S"))
        _write(c,p["id"],plan)
        _write(c,"project:"+str(p["pid"]),dict(id=p["id"],rev=p["rev"]+1))
        return {"budget_id":p["id"]}


def _done(p,record):
    with transaction() as c:
        return bool(_read(c,p["id"]))


confirmations.register("model.budget",label="模型呼叫上限",check=_check,execute=_apply,done=_done)


def _used(plan):
    return sum(r["reserved"] if r["actual"] is None else r["actual"] for r in plan["receipts"])


def status(pid):
    with read() as c:
        if not c.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
            raise RuleViolation("找不到專題。")
        head=_head(c,pid)
        response=dict(rev=head["rev"],isolated=netguard.isolated(),current=None,history=[])
        key=head["id"]
        while key and len(response["history"])<10:
            plan=_read(c,key)
            used=_used(plan)
            reason=None
            if plan["closed"] or plan["expires"]<=db.now():
                reason="已停用或到期"
            elif len(plan["receipts"])>=plan["calls"] or used+plan["ceiling"]>plan["limit"]:
                reason="次數或可預留額度不足"
            else:
                try:
                    if plan["mode"]!="隔離演練" and not _configured(plan):
                        reason="模型設定或備援已變更"
                    elif plan["scope_id"]!=_scope(c,plan["mode"]):
                        reason="授權已變更"
                except RuleViolation as ex:
                    reason=str(ex)
            item={k:plan[k] for k in ("id","mode","model","calls","limit","ceiling","opened","expires","closed")}
            item.update(review_model=plan.get("review_model"),review_calls=plan.get("review_calls",0),
                        review_revoked=plan.get("review_revoked"),review_attempts=_review_count(plan))
            item.update(local_advice=plan.get("local_advice",False),used=used,attempts=len(plan["receipts"]),blocked=reason,
                        pending=sum(r["actual"] is None for r in plan["receipts"]))
            if key==head["id"]:
                response["current"]=dict(item,receipts=plan["receipts"])
            response["history"].append(item)
            key=plan["previous"]
        return response


def revoke(pid,rev,review_only=False):
    with transaction() as c:
        head=_head(c,pid)
        if not head["id"] or head["rev"]!=rev:
            raise StaleWrite("額度已異動。")
        p=_read(c,head["id"])
        if p["closed"]:
            raise StaleWrite("額度已停用。")
        if review_only:
            if not p.get("review_model") or p.get("review_revoked"):
                raise StaleWrite("沒有可撤銷的審核模型。")
            p["review_revoked"]=db.now()
        else:
            p["closed"]=db.now()
        _write(c,p["id"],p)
        _write(c,"project:"+str(pid),dict(head,rev=rev+1))
    return status(pid)


def _review_guard(c,pid,purpose,model,plan,*,dispatch=False):
    guard = delegation_ticket.get()
    if guard:
        guard(c,pid,purpose,model,plan,dispatch=dispatch)
    if purpose!="版本獨立審查":
        return
    bound = review_ticket.get()
    if not bound or bound[0]!=plan["id"] or bound[1]!=model or plan.get("review_revoked"):
        raise RuleViolation("交叉審查的原額度或模型已變更。")
    bound[2](c,pid)


def reserve(pid, model, purpose, *, simulation=False, rev=None, request_id=None, validate=None):
    mode="隔離演練" if simulation else ("免費單次" if purpose==PROBE else "免費專題")
    with transaction() as c:
        head=_head(c,pid)
        if rev!=head["rev"] or not head["id"]:
            raise StaleWrite("沒有相符的有效額度。")
        p=_read(c,head["id"])
        if p["mode"]!=mode or not _allowed_model(p,model) or p["closed"] or p["expires"]<=db.now():
            raise RuleViolation("方案、期間或模型不符。")
        _review_guard(c,pid,purpose,model,p)
        if not simulation and not _configured(p):
            raise RuleViolation("模型設定已變更或啟用了備援，拒絕送出。")
        if model!=p["model"] and _review_count(p)>=p["review_calls"]:
            raise RuleViolation("審核模型次數已用完。")
        if purpose==PROBE and not simulation:
            from core import datasource
            if single_ticket.get()!=p["id"] or datasource.current(pid,conn=c)["data_type"]!="控制":
                raise RuleViolation("單次驗證專題來源或額度已變動。")
        if _scope(c,mode)!=p["scope_id"]:
            raise RuleViolation("模型授權已變更，請重新確認。")
        if request_id and any(x["request_id"]==request_id for x in p["receipts"]):
            raise StaleWrite("這次預留已處理，請重新讀取。")
        if len(p["receipts"])>=p["calls"] or _used(p)+p["ceiling"]>p["limit"]:
            raise RuleViolation("已達呼叫或額度上限。")
        if not simulation:
            if validate is None:
                raise RuleViolation("缺少個別資料授權核對。")
            validate()
        receipt=dict(model=model,id=uuid.uuid4().hex,reserved=p["ceiling"],actual=None,at=db.now(),request_id=request_id)
        p["receipts"].append(receipt)
        _write(c,p["id"],p)
        return p["id"],receipt["id"]


def dispatch(pid, model, purpose, rev, ticket, validate):
    """Last local admission point. Do not keep the write lock across network I/O."""
    from core import datasource
    with transaction() as c:
        head = _head(c,pid)
        if head["rev"] != rev or head["id"] != ticket[0]:
            raise StaleWrite("預留後授權有異動。")
        p = _read(c, ticket[0])
        _review_guard(c,pid,purpose,model,p,dispatch=True)
        if p["closed"] or _scope(c,p["mode"]) != p["scope_id"]:
            raise RuleViolation("預留後授權已失效。")
        if purpose == PROBE and (single_ticket.get()!=ticket[0] or datasource.current(pid,conn=c)["data_type"]!="控制"):
            raise RuleViolation("單次驗證範圍已變動。")
        r = next((x for x in p["receipts"] if x["id"]==ticket[1]),None)
        if not r or r.get("dispatched") or r["actual"] is not None or r["model"]!=model:
            raise RuleViolation("預留已使用或模型不符。")
        validate()
        if not _configured(p) or not _allowed_model(p,model) or p["expires"]<=db.now() or _scope(c,p["mode"])!=p["scope_id"]:
            raise RuleViolation("額度已到期或設定異動。")
        r["dispatched"]=db.now()
        _write(c,p["id"],p)


def settle(key, receipt_id, actual):
    with transaction() as c:
        p=_read(c,key)
        if not p:
            raise RuleViolation("找不到預留。")
        r=next((item for item in p["receipts"] if item["id"]==receipt_id),None)
        if not r or type(actual) is not int or not 0<=actual<=r["reserved"]:
            raise RuleViolation("結算金額或預留編號不符。")
        if r["actual"] is not None and actual!=r["actual"]:
            raise StaleWrite("這筆預留已結算。")
        if r["actual"] is None:
            r.update(actual=actual,settled=db.now())
            _write(c,key,p)


def simulate(pid,rev,request_id,actual,model=None):
    plan=status(pid)["current"]
    if not plan or not netguard.isolated() or plan["mode"]!="隔離演練":
        raise RuleViolation("只允許本機演練。")
    if actual is not None and actual>plan["ceiling"]:
        raise RuleViolation("結算不可高於單次上限。")
    token=reserve(pid,model if model is not None else plan["model"],PROBE,simulation=True,rev=rev,request_id=request_id)
    if actual is not None:
        settle(*token,actual)
    return status(pid)
