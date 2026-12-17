"""Local-only corrections of an unconfirmed proposal and bounded extraction reuse."""
import hashlib
import contextvars

import json
import re
import threading
from collections import OrderedDict
from copy import deepcopy

import db
from core import formal, intake_rules, permissions, projects
from core.tx import RuleViolation

chunk_scope=contextvars.ContextVar("intake_sources",default=())
_memo = OrderedDict()
_lock = threading.Lock()


def analyze_part(chunk, row, phase, analyze, ids):
    """Only offsets are cached. Rebuild evidence from the currently permitted document."""
    with _lock:
        pool = formal.intake_pool(formal.settings().get("local", []))
        key = (str(db.DATA_DIR),row["sha256"],hashlib.sha256(chunk.encode()).hexdigest(),json.dumps(pool,sort_keys=True))
        if row["uploaded_by"]=="學習平台":
            permissions.require("read:Moodle:intake_files")
        cache_id="intake-analysis:v1:"+hashlib.sha256(json.dumps(key[1:]).encode()).hexdigest()
        if pool and key not in _memo:
            try:
                saved=json.loads(db.get_meta(cache_id,"null"))
                if (isinstance(saved,list) and len(saved)==2 and saved[0] in [m["name"] for m in pool]
                    and isinstance(saved[1],list) and all(isinstance(pair,list) and len(pair)==2
                    and all(type(n) is int for n in pair) and 0<=pair[0]<pair[1]<=len(chunk)
                    and 6<=pair[1]-pair[0]<=240 for pair in saved[1])):
                    _memo[key]=saved
                    if len(_memo)>512:
                        _memo.popitem(last=False)
            except (ValueError, TypeError):
                pass
        if pool and key in _memo:
            model, spans = _memo[key]
            _memo.move_to_end(key)
            return [dict(text=chunk[a:b],evidence=chunk[a:b],source=row["original_name"])
                    for a,b in spans],model,True,0
        for count,chosen in enumerate(pool[:2] or [None],1):
            with formal.intake_candidate(chosen):
                token=chunk_scope.set(tuple(sorted(ids)))
                try:
                    from core import gate, provenance
                    try:
                        found,model,ok=analyze(chunk,row["id"],row["original_name"],phase)
                    except (gate.GateRefused, provenance.SourceError, permissions.PermissionDenied):
                        # Another model cannot remedy a source/permission failure.
                        return [],None,False,count
                finally:
                    chunk_scope.reset(token)
            if ok:
                if pool and model==chosen["name"]:
                    spans=[]
                    for x in found:
                        q=x["evidence"]
                        start=chunk.index(q)
                        spans.append((start,start+len(q)))
                    db.set_meta(cache_id,json.dumps([model,spans]))
                    _memo[key]=(model,spans)
                    if len(_memo)>512:
                        _memo.popitem(last=False)
                return found,model,True,count
        return found,model,False,count


def phase_state(name,clause):
    tag=re.escape(name)+r"(?:的)?(?:階段|專題|工作|部分|研究(?:專題|計畫|報告|內容|階段|工作|部分)?|專題研究|階段的研究|階段研究)?"
    clause=re.sub(r"\s+","",clause)
    if re.search(r"尚未全部完成|還未完成|尚未完全完成|並未|未曾|還未|是否|如果|假如|假設|若|不是說|不算|並非|不要|[?？]|嗎|何時|還沒確定",clause):
        return None
    prefix=tag+r"(?:目前|現在|都|全部|早|先前|之前|已經在|已在)?"
    if re.search(prefix+r"(?:還沒完成|沒完成|尚未完成|未完成|進行中|還在進行|重新進行)",clause):
        return False
    done=r"(?:已經|已)(?:都|全部)?(?:完成|結束|結案|交完)(?:了|囉)?"
    tail=r"(?=$|[！!、（(]|不再|不用|不需|請|並|現在|目前|接著|期末|接下來|所以|這次|但|而|正在|要延續)"
    if re.search(prefix+done+tail,clause) or re.search(done+tag+tail,clause):
        return True
    return None


def update_phases(layout,text):
    stages=layout["stages"]
    current=layout["current_stage"]
    for clause in re.split(r"[。；;，,\n]",text):
        for st in stages:
            name=st["name"]
            state=phase_state(name,clause)
            if state is not None:
                st["completed"]=state
                if not state:
                    current=name
            if re.search(r"(?:目前|現在|接著|接下來)(?:是|要|在|做|進行|處理|進入|繼續|只|的階段是|階段為|\s)*"+re.escape(name),clause):
                current=name
    active=[s["name"] for s in stages if not s.get("completed")]
    layout["current_stage"]=current if current in active or not active else active[0]
    layout["brief"]["outputs"]=list(dict.fromkeys(x for s in stages if not s.get("completed") for x in s["outputs"]))[:12]


def revise(previous,correction):
    from core.personal_intake import submission_outputs
    formal.require()
    payload=deepcopy(previous)
    payload.pop("dry_run",None)
    before=projects.preview(**payload,dry_run=True)
    ov=payload["overrides"]
    layout=ov.get("layout") or {}
    if not before.get("layout") or not layout.get("stages") or not layout.get("current_stage") or not layout.get("brief"):
        raise RuleViolation("請先產生建立建議。")
    for row in layout["stages"]:
        row.setdefault("outputs",[])
        row.setdefault("requirements",[])
    if layout.get("extend") and "期中" in correction and not any(s["name"]=="期中" for s in layout["stages"]):
        old=db.get_stage(layout["extend"],"期中")
        if old and not old["completed_at"] and any(phase_state("期中",c) for c in re.split(r"[。；;，,\n]",correction)):
            layout["stages"].insert(0,dict(name="期中",outputs=[],requirements=[],source_docs=[],areas=[]))
    original=deepcopy(ov)
    change=correction.strip()
    update_phases(layout,change)
    size=re.search(r"(?:人數|組員|小組|總共|共有|共|改為|改成|調整為|我們|一共|^)(?:總共|共有|有|為|是|改為|改成|調整為|：|:|\s)*([1-9]\d?|[一二兩三四五六七八九十]{1,3})\s*(?:個人|人|位)",change)
    if size:
        n=intake_rules.evidence("共有"+size[1]+"人")["team_size"]
        if not n:
            raise RuleViolation("請補充明確的專題人數。")
        layout["brief"]["team_size"]=n
        ov["kind"]="小組" if n>1 else "個人"
    if re.search(r"(?:改為|改成|這是|是|^)(?:個人專題|個人作業|個人$)",change):
        ov["kind"]="個人"
        layout["brief"]["team_size"]=1
    elif re.search(r"(?:小組專題|改為小組|改成小組|^小組$)",change):
        ov["kind"]="小組"
    for field,key in (("專題名稱","title"),("題目","topic"),("老師","teacher"),("學期","term_label")):
        match=re.search(field+r"\s*(?:改為|改成|是|：|:)\s*([^，。；,\n]{1,120})",change)
        if match:
            if key in ("teacher","term_label") and layout.get("moodle"):
                raise RuleViolation("關聯課程的教師和學期以平台為準。")
            (layout if key=="title" else ov)[key]=match[1].strip()
    for clause in re.split(r"[，。；,\n]",change):
        if not re.search("要求|必須|至少|需完成|須完成|需要完成|屬於|繳交|上傳",clause):
            continue
        targets=[st for st in layout["stages"] if st["name"] in clause]
        if len(targets)>1 or len(clause)>240:
            raise RuleViolation("請一次指定一個階段，並將要求分成短句。")
        st=targets[0] if targets else next(st for st in layout["stages"] if st["name"]==layout["current_stage"])
        req=dict(text=clause.strip(),source="使用者補充",evidence=clause.strip())
        if req not in st["requirements"]:
            st["requirements"].append(req)
        st["outputs"]=list(dict.fromkeys(st["outputs"]+submission_outputs("",clause)))
    update_phases(layout,"")
    if ov==original:
        raise RuleViolation("未辨識到變更。可補充「期中已完成，目前進行期末」「小組改為 5 人」或「專題名稱：…」。變更課程或附件請重新分析。")
    payload["text"]+="\n補充與修正："+change
    if len(payload["text"])>20000:
        raise RuleViolation("補充內容過長。")
    return dict(payload=payload,preview=projects.preview(**payload,dry_run=True))
