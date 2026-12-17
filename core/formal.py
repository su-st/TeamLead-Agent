"""Persistent user-selected local model pool and opt-in Gemini free-tier pool.
Network calls use fixed endpoints. No paid inference, downloads or automatic cloud escalation.
"""
import contextlib, contextvars
import os, json, re, time, threading, http.client
from datetime import datetime
from zoneinfo import ZoneInfo
from core.tx import RuleViolation, transaction
from core import netguard
import db
KEY='formal:models:v1'
_lock=threading.RLock()
_infer=threading.Lock()
_last_cloud=0.0


def enabled():
    return os.getenv('TEAMLEAD_FORMAL')=='1' and not netguard.isolated() and not os.getenv('TEAMLEAD_UAT')


def require():
    if not enabled(): raise RuleViolation('限正式個人工作區。')


def settings():
    require()
    return json.loads(db.get_meta(KEY) or '{}')


def _style_http_error(response):
    # Never persist the server body: it may echo user text or local paths.
    category = "服務未提供可辨識的原因"
    try:
        raw = response.read(4096).decode("utf-8", "replace")
        try:
            data = json.loads(raw)
            raw = data.get("error", "") if isinstance(data,dict) else ""
        except ValueError:
            pass
        for pattern,label in (
            (r"out of memory|not enough memory|requires more .*memory|failed to allocate|cannot allocate|paging file|記憶體不足", "記憶體或顯示記憶體不足"),
            (r"context length|context window|input too long|too many tokens", "輸入超過上下文限制"),
            (r"cuda error|cublas|vulkan error|device lost", "圖形運算裝置錯誤"),
            (r"runner.*(?:stopped|terminated|crash|exited)|unexpected eof|connection reset|forcibly closed", "推論程序或連線中斷"),
            (r"timed out|timeout|deadline exceeded", "推論逾時"),
            (r"failed to load|error loading model", "模型載入失敗"),
            (r"grammar|json schema|invalid format", "結構化輸出設定錯誤"),
        ):
            if isinstance(raw,str) and re.search(pattern,raw,re.I):
                category=label
                break
    except (ValueError,OSError,http.client.HTTPException,RecursionError):
        pass
    return RuleViolation(f"寫作風格分析未完成。Ollama HTTP {response.status}（{category}）。未建立規則，未自動重送。")


def _json_http(host,path,body=None,headers=None,local=False):
    c=(http.client.HTTPConnection(host,11434,timeout=180 if body else 5) if local else http.client.HTTPSConnection(host,timeout=90))
    try:
        c.request('POST' if body is not None else 'GET',path,json.dumps(body).encode() if body is not None else None,
                  {'Content-Type':'application/json',**(headers or {})})
        r=c.getresponse()
        if r.status!=200:
            if local and path=="/api/chat" and _private_style.get():
                from core import gate
                if gate.via_gate() and gate.attempt_scope()[1]=="歸納寫作規則":
                    raise _style_http_error(r)
            raise RuleViolation('模型服務回傳 HTTP '+str(r.status)+'，沒有自動重送。')
        raw=r.read(8*1024*1024+1)
        if len(raw)>8*1024*1024: raise ValueError()
        return json.loads(raw)
    except RuleViolation: raise
    except Exception: raise RuleViolation('模型服務連線或回覆失敗，請確認服務及本機資源。') from None
    finally: c.close()


def local_models():
    require()
    rows=_json_http('127.0.0.1','/api/tags',local=True).get('models',[])
    return [dict(name=x['name'],digest=x.get('digest'),size=x.get('size',0)) for x in rows
            if isinstance(x.get('name'),str) and re.fullmatch(r'[\w./:-]{1,180}',x['name'],re.ASCII)
            and not x.get('remote_model') and not x.get('remote_host') and 'cloud' not in x['name'].lower()]


def status():
    require()
    p=settings()
    from core import permissions
    return dict(local=p.get('local',[]),cloud=p.get('cloud',[]),daily=p.get('daily',0),cloud_enabled=bool(p.get('cloud')) and permissions.allowed('model:external'),
                local_enabled=bool(p.get('local')))


def configure(action,models=None,daily=None):
    require()
    from core import provider_catalog,gate,permissions
    with _lock:
        p=settings()
        if action=='status': return status()
        if action=='list': return dict(status(),models=local_models())
        if action=='local':
            found={x['name']:x for x in local_models()} if models else {}
            if any(x not in found for x in models): raise RuleViolation('本機型號已異動。')
            p['local']=[found[x] for x in models]
        elif action=='cloud':
            if models:
                cat=provider_catalog.manage('Gemini','refresh')
                valid={x['name'] for x in cat['models'] if x['generate']}
                if any(x not in valid or not x.startswith('gemini-') for x in models): raise RuleViolation('請選擇已驗證且本人核實免費的 Gemini 生成型號。')
                if type(daily)!=int or not 1<=daily<=1000: raise RuleViolation('請設定每日請求上限。')
                gate.declare_profile('免費',provider='Gemini',note='本人確認 Free Tier 未啟用計費；僅授權清單中的模型')
                permissions.grant('model:external',note='本人長期授權 Gemini，仍檢查個別內容權限')
            else:
                permissions.revoke('model:external')
            p.update(cloud=models,daily=daily if models else 0)
        else: raise RuleViolation('不支援的設定。')
        db.set_meta(KEY,json.dumps(p,ensure_ascii=False))
        return status()


def _order(rows):
    # Prefer larger installed models within the user's approved pool; no loading/download during selection.
    return sorted(rows,key=lambda x:x.get('size',0),reverse=True)


def intake_pool(rows):
    # Avoid using a sub-billion pocket model as the second structured document
    # reader when an authorized general model is available. Never add a model.
    ordered=_order(rows)
    general=[m for m in ordered if not re.search(r"mnn[-_. ]?pocket",m["name"],re.I)]
    return general or ordered


def disable_cloud():
    require()
    from core import permissions
    p=settings()
    p.update(cloud=[],daily=0)
    db.set_meta(KEY,json.dumps(p,ensure_ascii=False))
    permissions.revoke("model:external")


def _cloud_available(p):
    if _last_cloud and time.monotonic()-_last_cloud<12: return False
    try:
        day=datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        return int(db.get_meta("formal:gemini:usage:"+day) or 0)<p.get("daily",0)
    except Exception: return False


_candidate=contextvars.ContextVar("intake_candidate",default=None)


@contextlib.contextmanager
def intake_candidate(row):
    token=_candidate.set(row)
    try:
        yield
    finally:
        _candidate.reset(token)


_private_style = contextvars.ContextVar("private_style",default=False)


@contextlib.contextmanager
def private_style():
    token = _private_style.set(True)
    try:
        yield
    finally:
        _private_style.reset(token)


def choose(purpose,allow_cloud):
    p=settings(); local=_order(p.get('local',[])); cloud=p.get('cloud',[])
    if purpose=="建案文字分析":
        local=intake_pool(local)
    if purpose=="建案文字分析" and _candidate.get() is not None:
        if _candidate.get() not in local:
            raise RuleViolation("本機模型授權已變更。")
        return 'Ollama',_candidate.get()['name']
    if _private_style.get():
        allow_cloud=False  # preference text and samples in this flow are local-only
    complex_task=any(s in purpose for s in ('審核','審查','題目','規劃','對話','核驗','檢查','目標'))
    if cloud and allow_cloud and purpose!="建案文字分析" and _cloud_available(p) and (complex_task or not local): return 'Gemini',cloud[0]
    if local: return 'Ollama',local[0]['name']
    raise RuleViolation('沒有已授權的可用本機模型，或此內容尚未獲准使用 Gemini。請先完成模型服務設定。')


def _reserve_cloud(model):
    global _last_cloud
    p=settings()
    if model not in p.get('cloud',[]): raise RuleViolation('Gemini 型號授權已撤回。')
    # Fixed conservative 12-second spacing; counted before dispatch, including failures.
    if _last_cloud and time.monotonic()-_last_cloud<12: raise RuleViolation('Gemini 請求間隔未到，暫不送出。')
    try: day=datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat()
    except Exception: raise RuleViolation('無法確認 Gemini 日額度重置時區，已停止。') from None
    key='formal:gemini:usage:'+day
    with transaction() as c:
        row=c.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
        n=int(row[0]) if row else 0
        if n>=p.get('daily',0): raise RuleViolation('已達本人設定的 Gemini 每日請求上限。')
        c.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',(key,str(n+1)))
    _last_cloud=time.monotonic()


class IncompleteLocalSummary(RuleViolation):
    """Only the optional Ollama history summary may be deferred."""


_review_shape = contextvars.ContextVar("supplement_review_shape",default=None)


@contextlib.contextmanager
def supplement_format(count, rules, choices=None):
    """Bound only the current supplement call, never change dispatch or enable retries."""
    token = _review_shape.set((count,rules,choices))
    try:
        yield
    finally:
        _review_shape.reset(token)


def _review_schema(count,rules,choices=None):
    def short(n):
        return {"type":"string","maxLength":n}
    def record(fields):
        return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}
    item=record({"結果":{"type":"string","enum":["達到","部分達到","未達到","無法判斷"]},
                 "依據":short(60),"報告依據":short(60),"說明":short(120),"修改建議":short(80)})
    if choices is not None:
        primary,report=choices
        for field,keys in (("依據",list(primary)),("報告依據",list(report))):
            item["properties"][field]={"type":"string","enum":[*keys,""]}
    fields={"判斷":{"type":"array","items":item,"minItems":count,"maxItems":count}}
    if rules:
        fields["風格建議"]={"type":"array","items":record({"規則":short(20),"原文":short(60),"建議":short(80)}),
                           "maxItems":3*rules}
    return record(fields)


def infer(prompt,system,want_json):
    require()
    from core import gate,provider_catalog
    import llm
    pre=getattr(gate._ctx,'prepared',None)
    if not gate.via_gate() or not pre or not pre.get('formal_route'): raise RuleViolation('缺少資料閘道。')
    provider,model=pre['formal_route']
    with _infer:
        gate.validate_dispatch(model,prompt,system)
        if provider=='Ollama':
            found={x['name']:x for x in local_models()}
            approved=next((x for x in settings().get('local',[]) if x['name']==model),None)
            if not approved or found.get(model)!=approved: raise RuleViolation('本機模型已移除或更新，請重新核對。')
            messages=([{'role':'system','content':system}] if system else [])+[{'role':'user','content':prompt}]
            body=dict(model=model,messages=messages,stream=False,keep_alive=0,options=dict(num_ctx=8192,num_predict=3072,temperature=0.2))
            if want_json: body['format']='json'
            learning = want_json and _private_style.get() and gate.attempt_scope()[1]=="歸納寫作規則"
            if learning:
                # Bound prefill working memory without dropping any sample or changing the model.
                body["options"]["num_batch"]=256
            shape=_review_shape.get() if want_json and gate.attempt_scope()[1]=="成果審核" else None
            if shape:
                body["format"]=_review_schema(*shape)
                body["options"]["temperature"]=0
            gate.validate_dispatch(model,prompt,system)
            if approved not in settings().get("local",[]):
                raise RuleViolation("本機模型授權已變更。")
            r=_json_http('127.0.0.1','/api/chat',body,local=True)
            if learning and (r.get('done') is not True or r.get('done_reason') not in (None, 'stop')):
                raise RuleViolation('寫作風格回覆未完整結束，未建立規則，未自動重送。')
            if shape and (r.get("done") is not True or r.get("done_reason") not in (None,"stop")):
                reason=r.get("done_reason")
                reason=reason if reason in ("length","stop") else "unknown"
                counts=" ".join(f"{k}={r[k]}" for k in ("prompt_eval_count","eval_count") if type(r.get(k)) is int)
                raise RuleViolation(f"本機回覆未完整結束。done={r.get('done') is True} done_reason={reason} {counts}")
            if r.get('done') is not True or r.get('done_reason')=='length':
                if gate._ctx.budget[1]=='對話摘要' and want_json:
                    done='true' if r.get('done') is True else 'false' if r.get('done') is False else 'unknown'
                    reason=r.get('done_reason')
                    reason=reason if reason in ('length','stop') else 'unknown'
                    counts=' '.join(f"{k}={r[k]}" for k in ('prompt_eval_count','eval_count') if type(r.get(k)) is int)
                    raise IncompleteLocalSummary(f"本機摘要未完整結束。done={done} done_reason={reason} {counts}")
                raise RuleViolation('本機回覆未完整結束。')
            answer=r.get('message',{}).get('content')
        else:
            if model not in settings().get('cloud',[]):
                raise RuleViolation('Gemini 已撤銷。')
            key=provider_catalog.formal_gemini_key(model)
            _reserve_cloud(model)
            gate.validate_dispatch(model,prompt,system)
            body={'contents':[{'role':'user','parts':[{'text':prompt}]}], 'generationConfig':{'maxOutputTokens':8192,'temperature':0.2}}
            if system: body['systemInstruction']={'parts':[{'text':system}]}
            if want_json: body['generationConfig']['responseMimeType']='application/json'
            r=_json_http('generativelanguage.googleapis.com','/v1beta/models/'+model+':generateContent',body,{'x-goog-api-key':key})
            candidates=r.get('candidates') or []
            if not candidates or candidates[0].get('finishReason')!='STOP': raise RuleViolation('Gemini 未完整產出內容。')
            answer=''.join(x.get('text','') for x in candidates[0].get('content',{}).get('parts',[]) if not x.get('thought'))
        if not isinstance(answer,str) or not answer.strip(): raise RuleViolation('模型沒有有效回覆。')
        if _review_shape.get() and want_json and gate.attempt_scope()[1]=="成果審核":
            try:
                parsed=json.loads(answer)
            except ValueError:
                raise RuleViolation("補件審核缺少完整 JSON，未採用回覆。") from None
            if not isinstance(parsed,dict):
                raise RuleViolation("補件審核格式不完整，未採用回覆。")
        llm.last_model=model
        return answer
