"""Opt-in, process-local provider scope for the synthetic acceptance station."""
import contextvars
import http.client
import json
import os
import re
import secrets
import threading
import time

import db
from core import netguard
from core.tx import RuleViolation

_kind = ""
_folder = None
_epoch = ""
_until = 0
_remaining = 0
_short = False
_models = []
_choice = None
_seen = None
_lock = threading.RLock()
_lane = contextvars.ContextVar("uat_socket",default="")
_secret = contextvars.ContextVar("probe_secret",default=None)


def activate(folder,kind):
    global _folder,_kind,_epoch
    _folder,_kind,_epoch=folder,kind,secrets.token_hex(16)


def guard(event,args):
    """Deny other Python socket clients, redirects and proxy destinations."""
    if event not in ("socket.connect","socket.getaddrinfo","socket.sendto"):
        return
    host,port=(args[:2] if event=="socket.getaddrinfo" else args[1][:2])
    lane=_lane.get()
    if lane=="self-pipe" and host=="127.0.0.1" and port!=11434:
        return
    if lane=="Ollama" and (host,port)==("127.0.0.1",11434):
        return
    if lane in ("Moodle","Crossref") and port==443 and _kind=="Ollama":
        from core.station_tools import HOSTS
        if event=="socket.getaddrinfo" and host==HOSTS[lane]:
            return
        if event=="socket.connect" and host in getattr(_addresses,"valid",()):
            return
    if lane.startswith("catalog:") and _kind in ("Ollama","Gemini") and port==443:
        from core.provider_catalog import HOSTS
        if event=="socket.getaddrinfo" and host==HOSTS.get(lane[8:]):
            return
        if event=="socket.connect" and host in getattr(_addresses,"valid",()):
            return
    if lane=="Gemini" and _kind=="Gemini" and port==443:
        if event=="socket.getaddrinfo" and host=="generativelanguage.googleapis.com":
            return
        if event=="socket.connect" and host in getattr(_addresses,"valid",()):
            return
    raise PermissionError("測試站未授權此目的地。")


_addresses=threading.local()


def install_dns():
    import socket
    # Windows asyncio creates its wakeup pipe via a temporary loopback socket.
    pair=socket.socketpair
    def wakeup(*args,**kw):
        marker=_lane.set("self-pipe")
        try:
            return pair(*args,**kw)
        finally:
            _lane.reset(marker)
    socket.socketpair=wakeup
    lookup=socket.getaddrinfo
    def resolve(host,port,*args,**kw):
        rows=lookup(host,port,*args,**kw)
        if (_lane.get() in ("Moodle","Crossref","Gemini") or _lane.get().startswith("catalog:")) and port==443:
            from core.station_tools import allowed_addresses
            _addresses.valid=allowed_addresses(rows)
            rows=[r for r in rows if r[4][0] in _addresses.valid]
        return rows
    socket.getaddrinfo=resolve


def require(kind):
    if (not kind or kind!=_kind or netguard.isolated() or db.DATA_DIR.resolve()!=_folder
            or os.getenv("TEAMLEAD_UAT")!=kind or os.getenv("TEAMLEAD_NO_NOTIFY")!="1"):
        raise RuleViolation("僅能由獨立合成測試站操作。")


def live():
    return _kind=="Ollama" and time.monotonic()<_until


def status():
    if not _kind:
        return dict(station="",models=[])
    require(_kind)
    with _lock:
        return dict(station=_kind,alias=os.getenv("MODEL_MAIN",""),models=_models if live() else [],updated=_seen if live() else None,
                    single=_short,seconds=max(0,int(_until-time.monotonic())),reads=_remaining if live() else 0,
                    model=(_choice or {}).get("name") if live() else os.getenv("MODEL_MAIN") if _kind=="Gemini" else None)


def scope(provider,mode):
    require(provider)
    if provider=="Gemini" and mode=="免費單次":
        return _epoch
    if provider=="Ollama" and live() and _choice and (mode=="免費單次" or (mode=="免費專題" and not _short)):
        return _epoch+_choice["digest"]
    raise RuleViolation("服務、測試範圍或時限不符。")


def _http(path,body=None):
    conn=http.client.HTTPConnection("127.0.0.1",11434,timeout=45 if body else 4)
    tok=_lane.set("Ollama")
    try:
        conn.request("POST" if body else "GET","/api/"+path,
                     json.dumps(body).encode() if body else None,{"Content-Type":"application/json"})
        res=conn.getresponse()
        if res.status!=200:
            raise ValueError()
        data=res.read(1048577)
        if len(data)>1048576:
            raise ValueError()
        return json.loads(data)
    except Exception:
        raise RuleViolation("Ollama 未完成請求。檢查本機服務、模型及可用記憶體，不自動重試。") from None
    finally:
        conn.close()
        _lane.reset(tok)


def _read(path,epoch):
    global _remaining
    with _lock:
        require("Ollama")
        if not live() or _epoch!=epoch or _remaining<=0:
            raise RuleViolation("清單授權已到期、用完或撤銷。")
        _remaining-=1
    return _http(path)["models"]


def sync():
    global _models,_seen,_choice
    epoch=_epoch
    try:
        tags=_read("tags",epoch)
        running={m["digest"]:m for m in _read("ps",epoch)}
        rows=[]
        for m in tags:
            name=m["name"]
            if (not re.fullmatch(r"[\w.-]+(:[\w.-]+)?",name,re.ASCII) or "cloud" in name.lower()
                    or m.get("remote_host") or m.get("remote_model") or m.get("details",{}).get("format")!="gguf"
                    or not re.fullmatch("[a-f0-9]{64}",m["digest"]) or int(m["size"])<=0):
                continue
            active=running.get(m["digest"])
            rows.append(dict(name=name,digest=m["digest"],size=int(m["size"]),
                             loaded=bool(active),vram=(active or {}).get("size_vram")))
    except Exception as err:
        with _lock:
            if epoch==_epoch:
                _models,_seen,_choice=[],None,None
        if isinstance(err,RuleViolation):
            raise
        raise RuleViolation("清單格式異常，已停止推論。") from None
    with _lock:
        if epoch!=_epoch or not live():
            raise RuleViolation("清單已失效。")
        _models,_seen=rows,db.now()
        if _choice and not any(same(m,_choice) for m in rows):
            _choice=None
        return status()


def same(a,b):
    return a["name"]==b["name"] and a["digest"]==b["digest"]


def operate(action,**v):
    global _until,_epoch,_choice,_remaining,_models,_seen,_short
    require(_kind)
    if action=="probe":
        return probe(**v)
    if action=="revoke":
        with _lock:
            if _kind=="Ollama":
                os.environ["MODEL_MAIN"]=""
            _until,_epoch,_choice,_remaining,_models,_seen=0,secrets.token_hex(16),None,0,[],None
        return status()
    require("Ollama")
    if action in ("connect","single"):
        operate("revoke")
        with _lock:
            _short=action=="single"
            _until,_remaining=(time.monotonic()+300,8) if _short else (time.monotonic()+900,80)
    elif action=="select":
        from core import gate
        with _lock:
            row=next((m for m in _models if same(v,m)),None)
            if not live() or not row:
                raise RuleViolation("請重新同步。")
            _choice=row
            _epoch=secrets.token_hex(16)
            os.environ["MODEL_MAIN"]="ollama-"+row["digest"][:16]
        gate.declare_profile("免費",provider="Ollama",note="本機合成測試")
        return status()
    elif action!="sync":
        raise RuleViolation("不支援此操作。")
    return sync()


def infer(model,prompt,system,want_json):
    """Use the existing gate, atomic shared budget and last-mile provenance check."""
    import llm
    from core import gate,model_budget,datasource
    require("Ollama")
    epoch,selected=_epoch,_choice
    pid,purpose,rev=gate.attempt_scope()
    if pid is None and purpose=="建案文字分析":
        from core import intake_analysis
        return intake_analysis.infer(model,prompt,system,want_json)
    if not selected or not pid or not gate.via_gate() or model!=llm.main_model():
        raise RuleViolation("請選取本機模型與控制專題。")
    if purpose==model_budget.PROBE and (prompt!=model_budget.SAMPLE or system):
        raise RuleViolation("僅允許固定合成句。")
    def validate():
        require("Ollama")
        if (epoch!=_epoch or not live() or not _choice or not same(selected,_choice)
                or datasource.current(pid)["data_type"]!="控制"):
            raise RuleViolation("專題來源或本機服務授權有異動。")
        gate.validate_dispatch(model,prompt,system)
    msgs=([dict(role="system",content=system)] if system else [])+[dict(role="user",content=prompt)]
    body=dict(model=selected["name"],messages=msgs,stream=False,keep_alive=0,
              options=dict(num_predict=1024,num_ctx=4096))
    if want_json:
        body["format"]="json"
    if purpose=="規劃分工" and want_json:
        body["options"].update(num_ctx=8192,num_predict=3072,temperature=0.2)
        string={"type":"string"}
        item={"type":"object","properties":{key:string for key in ("名稱","類型","階段","負責線","要做什麼","交付格式","工作量","給AI的提示")}}
        for field in ("對應目標","完成標準"):
            item["properties"][field]={"type":"array","items":string}
        item["required"]=["名稱","負責線","階段","對應目標","要做什麼","完成標準","交付格式"]
        item["additionalProperties"]=False
        group={"type":"array","items":{"type":"object","properties":{"名稱":string,"說明":string},"required":["名稱"]}}
        body["format"]={"type":"object","required":["任務"],"properties":{
            "階段":group,"負責線":group,
            "任務":{"type":"array","minItems":1,"items":item},"拆分說明":string},
            "additionalProperties":False}
        count=re.search(r"目標分組數=([1-8])$",prompt)
        if count:
            del item["properties"]["對應目標"]
            item["required"].remove("對應目標")
            groups={f"G{i+1}":{"type":"array","minItems":1,"items":item} for i in range(int(count[1]))}
            body["format"]={"type":"object","required":list(groups),"properties":groups,"additionalProperties":False}
    if purpose in ("對話","風格潤飾","歸納規則"):
        body["options"].update(num_ctx=8192,num_predict=2048,temperature=0.2,repeat_penalty=1.15)
    if purpose=="對話委派判斷" and want_json:
        body["options"].update(num_ctx=8192,temperature=0.1)
        body["format"]={"type":"object","required":["委派"],"additionalProperties":False,
                        "properties":{"委派":{"type":"string","enum":["無","資源風險分析","題目檢查"]}}}
    if purpose=="歸納寫作規則" and want_json:
        body["options"].update(num_ctx=8192,temperature=0.15)
        body["format"]={"type":"object","required":["規則"],"properties":{"規則":{"type":"array","items":{
            "type":"object","required":["例句","內容"],"additionalProperties":False,
            "properties":{"例句":{"type":"string"},"內容":{"type":"string"}}}}},"additionalProperties":False}
    if purpose=="風格潤飾" and want_json:
        fields={k:{"type":"string"} for k in ("原文","修改後","依據")}
        fields["方式"]={"type":"string","enum":["取代","新增"]}
        body["format"]={"type":"object","required":["修改"],"additionalProperties":False,"properties":{
            "修改":{"type":"array","maxItems":20,"items":{"type":"object","properties":fields,
                  "required":list(fields),"additionalProperties":False}},"說明":{"type":"string"}}}
    sync()
    ticket=model_budget.reserve(pid,model,purpose,rev=rev,validate=validate)
    model_budget.dispatch(pid,model,purpose,rev,ticket,validate)
    result=_http("chat",body)
    answer=result.get("message",{}).get("content")
    if (result.get("done") is not True or result.get("model")!=selected["name"]
            or result.get("done_reason")=="length" or not isinstance(answer,str) or not answer.strip()):
        raise RuleViolation("本機回覆不完整或型號不符，保留預留紀錄。")
    model_budget.settle(*ticket,0)
    llm.last_model=model
    return answer


def probe(pid,budget,key=None,use_saved=False):
    if use_saved:
        from core.provider_catalog import gemini_key
        key=gemini_key()
    from core import model_budget as mb,gate,datasource
    require(_kind)
    plan=mb.status(pid)["current"]
    if (not plan or plan["id"]!=budget or plan["blocked"] or plan["attempts"] or plan["mode"]!="免費單次"
            or plan["calls"]!=1 or plan["limit"] or plan["ceiling"] or plan["review_model"]
            or datasource.current(pid)["data_type"]!="控制" or bool(key)!=(_kind=="Gemini")
            or len(db.query("SELECT id FROM projects"))!=1
            or db.query("SELECT id FROM jobs WHERE status IN ('待執行','執行中','等待確認') LIMIT 1")):
        raise RuleViolation("需要唯一控制專題、無待執行工作及有效單次零費用核准。")
    token=mb.single_ticket.set(budget)
    marker=_secret.set(key)
    try:
        chunks=[]
        result,mock=gate.stream_text(mb.PROBE,mb.SAMPLE,project_id=pid,sources=[],
                                     on_delta=lambda s:chunks.append(len(s)),model=plan["model"])
        return dict(matched=not mock and bool(chunks) and result.strip()=="BLUE-27",chunks=len(chunks))
    except Exception:
        raise RuleViolation("驗證中止，請核對預留紀錄與授權。不自動重送。") from None
    finally:
        _secret.reset(marker)
        mb.single_ticket.reset(token)
