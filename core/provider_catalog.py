"""Explicit authenticated metadata requests only. No model probes or redirects."""
import http.client
import json
import re
import threading
from urllib.parse import urlencode
from core import station, local_vault
from core.tx import RuleViolation

HOSTS={"Gemini":"generativelanguage.googleapis.com","OpenAI":"api.openai.com","Claude":"api.anthropic.com"}
_lock=threading.RLock()
_cache={}
_keys={}


def _page(service,key,cursor):
    host=HOSTS[service]
    headers={"Accept":"application/json"}
    if service=="Gemini":
        path="/v1beta/models?"+urlencode({"pageSize":100,**({"pageToken":cursor} if cursor else {})})
        headers["x-goog-api-key"]=key
    elif service=="Claude":
        path="/v1/models?"+urlencode({"limit":100,**({"after_id":cursor} if cursor else {})})
        headers.update({"x-api-key":key,"anthropic-version":"2023-06-01"})
    else:
        headers["Authorization"]="Bearer "+key
        path="/v1/models"
    c=http.client.HTTPSConnection(host,timeout=10)
    token=station._lane.set("catalog:"+service)
    try:
        c.request("GET",path,headers=headers)
        res=c.getresponse()
        if res.status!=200:
            raise RuleViolation("供應商未允許列出模型，請檢查金鑰、權限或額度。")
        raw=res.read(2097153)
        if len(raw)>2097152:
            raise ValueError()
        return json.loads(raw)
    finally:
        c.close()
        station._addresses.valid=set()
        station._lane.reset(token)


def _models(service,key):
    rows={}
    cursor=None
    for _ in range(5):
        r=_page(service,key,cursor)
        for item in r["models" if service=="Gemini" else "data"]:
            model=(item.get("name") or item.get("id") or "").removeprefix("models/")
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}",model) or key in model:
                continue
            rows[model]=dict(name=model,generate="generateContent" in item.get("supportedGenerationMethods",[]) if service=="Gemini" else None,
                             context=item.get("inputTokenLimit") if type(item.get("inputTokenLimit"))==int else None)
        cursor=r.get("nextPageToken") if service=="Gemini" else r.get("last_id") if r.get("has_more") else None
        if not cursor:
            break
    return dict(models=list(rows.values()),partial=bool(cursor))


def manage(service,action,key=None,save=False):
    if service not in HOSTS:
        raise RuleViolation("未支援的模型服務。")
    from core import formal
    if formal.enabled():
        if service=="Gemini" and action in ("verify","forget","import"):
            formal.disable_cloud()
        if action=="import" and service=="Gemini":
            local_vault.import_previous_gemini()
            action="refresh"
    else:
        if action=="import": raise RuleViolation("只可在正式工作區匯入既有憑證。")
        station.require(station._kind)
    if not formal.enabled() and station._kind not in ("Ollama","Gemini"):
        raise RuleViolation("限獨立站台。")
    with _lock:
        if action=="forget":
            _cache.pop(service,None)
            _keys.pop(service,None)
            local_vault.access(service,"forget")
        elif action in ("verify","refresh"):
            try:
                if action=="refresh":
                    key=_keys.get(service) or local_vault.access(service,"read")["key"]
                result=_models(service,key)
                if action=="verify":
                    if save:
                        local_vault.access(service,"save",{"key":key})
                    else:
                        local_vault.access(service,"forget")
                import db
                _cache[service]=dict(result,verified=db.now())
                _keys[service]=key
            except Exception:
                _cache.pop(service,None)
                _keys.pop(service,None)
                raise RuleViolation("型號驗證失敗，請檢查網路、金鑰與清單權限。未啟用新金鑰，不自動重送。") from None
        return dict(_cache.get(service,{"models":[]}),saved=local_vault.access(service),session=service in _keys)


def gemini_key():
    station.require("Gemini")
    with _lock:
        if "Gemini" not in _keys or not any(m["generate"] and m["name"]==station.status()["model"]
                                            for m in _cache["Gemini"]["models"]):
            raise RuleViolation("請先驗證此型號的金鑰與生成能力。")
        return _keys["Gemini"]


def formal_gemini_key(model):
    from core import formal
    formal.require()
    with _lock:
        if "Gemini" not in _keys:
            manage("Gemini","refresh")
        if not any(m["generate"] and m["name"]==model for m in _cache.get("Gemini",{}).get("models",[])):
            raise RuleViolation("Gemini 型號已無法使用。")
        return _keys["Gemini"]
