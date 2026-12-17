"""Project intake on v8. Stage rows remain authoritative for ordering and deadlines."""
from datetime import datetime
import json
import re
import uuid

import db
from core import course_catalog, intake_rules
from core.tx import RuleViolation, StaleWrite


def stage_name(s):
    if (not isinstance(s,str) or not re.fullmatch(r"[\w一-鿿][\w一-鿿 ()（）-]{0,39}",s)
            or s!=s.strip() or re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])",s)):
        raise RuleViolation("階段需為 1–40 字的安全名稱，不能使用保留檔名或路徑。")
    return s


def inferred_names(text, suggestions=()):
    """Only validated names can cross from free text into stage storage."""
    terms=set(re.findall("期中|期末",text))
    if terms:
        return [s for s in ("期中","期末") if s in terms]
    explicit=re.findall(r"階段(?:名稱)?[：:][ \t]*([^，,。\n；;]*)",text)
    for candidates in (explicit,suggestions):
        result={}
        for item in candidates:
            if not isinstance(item,str):
                continue
            try:
                name=stage_name(item.strip())
            except RuleViolation:
                continue
            result.setdefault(name.casefold(),name)
        if result:
            return list(result.values())
    return []


def label(s):
    if not isinstance(s,str) or len(s)>120 or any(ord(c)<32 for c in s):
        raise RuleViolation("請提供 120 字內的單行名稱。")
    return s.strip()


def when(s):
    if not s:
        return ""
    try:
        dt=datetime.strptime(s,"%Y-%m-%dT%H:%M" if "T" in s else "%Y-%m-%d")
        if dt.isoformat(timespec="minutes")[:len(s)]!=s or len(s) not in (10,16):
            raise ValueError()
    except (TypeError,ValueError):
        raise RuleViolation("日期請用 YYYY-MM-DD 或含小時分鐘的本地日期時間。")
    return s


def profile(pid,c=None):
    key=f"intake:{pid}"
    if c is None:
        raw=db.get_meta(key)
    else:
        r=c.execute("SELECT value FROM meta WHERE key=?",(key,)).fetchone()
        raw=r[0] if r else None
    return json.loads(raw or "{}")


def courses():
    seen={}
    for p in db.query("SELECT * FROM projects WHERE non_course=0 ORDER BY id DESC"):
        attrs=profile(p["id"])
        rows=attrs.get("courses") or [dict(course=p["course"],teacher=p["teacher"] or "",term_label=p["term_label"] or "")]
        for x in rows:
            if x["course"]:
                seen.setdefault((x["course"],x["term_label"],x["teacher"]),dict(course=x["course"],
                    teacher=x["teacher"],term_label=x["term_label"],origin="本機"))
    return {"courses":list(seen.values())}


def _list(items):
    if not isinstance(items,list) or len(items)>100 or any(not isinstance(x,dict) for x in items):
        raise RuleViolation("一次最多處理一百筆。")
    return items


def _id(v):
    if type(v)!=int or not 0<v<2**53:
        raise RuleViolation("課程、作業或專題編號無效。")
    return v


def _stamp(pid):
    p=db.get_project(pid)
    if not p:
        raise StaleWrite("原專題不存在。")
    return [p["rev"],profile(pid).get("revision"),[[r["id"],r["rev"],r["deadline"]] for r in db.list_stages(pid)]]


def prepare(raw,f,text):
    if not isinstance(raw,dict):
        raise RuleViolation("請檢查專題建立方案。")
    name=re.search(r"(?:專題名稱|計畫名稱|專案名稱)\s*[:：]\s*([^，,。\n]{1,100})",text)
    title=label(raw.get("title","")) or (name.group(1).strip() if name else "")
    if f.get("non_course"):
        if raw.get("courses") or raw.get("moodle"):
            raise RuleViolation("非課程專題不能同時選課。")
        f["course"]="非課程專題"
        f["teacher"]=f["term_label"]=""
    linked=[]
    if raw.get("moodle"):
        ref=course_catalog.selection(_id(raw["moodle"]))
        linked.append(ref)
        for k in ("course","teacher","term_label"):
            if ref[k]:
                f[k]=ref[k]
        ref.update({k:f.get(k) or "" for k in ("teacher","term_label")})
    elif not f.get("non_course") and f.get("course"):
        linked.append({k:label(f.get(k) or "") for k in ("course","teacher","term_label")})
    for row in _list(raw.get("courses",[])):
        item={k:label(row.get(k,"")) for k in ("course","teacher","term_label")}
        if item["course"] and not any(all(x[k]==item[k] for k in item) for x in linked):
            linked.append(item)
    extend=raw.get("extend")
    if extend is not None:
        _id(extend)
        orig=db.get_project(extend)
        if not orig or orig["course"]!=f.get("course") or bool(orig["non_course"])!=bool(f.get("non_course")):
            raise RuleViolation("請選擇同一課程的既有專題。")
        if f.get("term_label") and orig["term_label"] and f["term_label"]!=orig["term_label"]:
            raise RuleViolation("學期不符，請確認是否要建立不同專題。")
        title=profile(extend).get("title") or orig["topic"] or orig["course"]
    given=_list(raw.get("stages",[]))
    if not given:
        names=inferred_names(text) or list(f.get("deadlines",{}))
        given=[dict(name=n) for n in names or ["探索"]]
    stages=[]
    used=set()
    for index,row in enumerate(given,1):
        try:
            st=stage_name(row.get("name"))
        except RuleViolation:
            raise RuleViolation(f"請修正第 {index} 個階段名稱。可用 1–40 字的文字或數字，例如「研究設計」。請勿使用斜線、路徑或保留檔名。") from None
        if st.casefold() in used:
            raise RuleViolation("階段名稱重複。")
        used.add(st.casefold())
        areas=[]
        for area in _list(row.get("areas",[])):
            x=dict(name=label(area.get("name")),official=when(area.get("official")),internal=when(area.get("internal")))
            if area.get("assignment") is not None:
                x.update(course_catalog.selection(_id(raw.get("moodle")),_id(area["assignment"])))
                x["course_id"]=raw["moodle"]
            if not x["name"] or any(a["name"]==x["name"] for a in areas):
                raise RuleViolation("繳交區名稱必填且同階段不能重複。")
            if x["internal"] and x["official"] and x["internal"]>x["official"]+("T23:59" if len(x["official"])==10 else ""):
                raise RuleViolation("內部截止不能晚於正式截止。")
            areas.append(x)
        if not areas and (f.get("deadlines") or {}).get(st):
            areas.append(dict(name=st+"繳交",official=when(f["deadlines"][st]),internal=""))
        stage = dict(name=st,areas=areas)
        if "outputs" in row:
            items=row["outputs"]
            if not isinstance(items,list) or len(items)>20 or any(not isinstance(x,str) or not x.strip() or len(x)>80 for x in items):
                raise RuleViolation("請核對階段成果名稱。")
            stage["outputs"]=list(dict.fromkeys(x.strip() for x in items))
        if 'requirements' in row or 'source_docs' in row:
            from core import formal, uploads
            formal.require()
            if "completed" in row:
                if type(row["completed"]) is not bool:
                    raise RuleViolation("階段狀態必須明確。")
                stage["completed"]=row["completed"]
            req=[]
            items=row.get("requirements",[])
            if not isinstance(items,list) or len(items)>5000 or any(not isinstance(q,dict) for q in items):
                raise RuleViolation("階段要求格式錯誤或超過五千筆，請分批整理。")
            for item in items:
                clean={k:item.get(k,'') for k in ('text','source','evidence')}
                if any(not isinstance(v,str) or not v.strip() or len(v)>240 for v in clean.values()):
                    raise RuleViolation('請核對成果要求及來源。')
                req.append(clean)
            stage['requirements']=req
            docs=[]
            for item in _list(row.get('source_docs',[])):
                uid=_id(item.get('id'))
                r=uploads.for_project([uid],None,purposes=('專題預覽',))[0]
                if r['project_id'] is not None or r['text_status']!='已擷取':raise RuleViolation('附件已被使用或無法讀取。')
                # Live selection already checks the session and its current grants.
                if r["uploaded_by"]=="學習平台" and not raw.get("moodle"):
                    from core import permissions
                    permissions.require("real:Moodle")
                    permissions.require("read:Moodle:intake_files")
                if any(d['id']==uid for d in docs):continue
                docs.append(dict(id=uid,name=r['original_name'],source='學習平台' if r['uploaded_by']=='學習平台' else '上傳',sha=r['sha256']))
            stage['source_docs']=docs
        stages.append(stage)
    title=title or f.get("topic") or ("探索中的專題" if not f.get("course") else f["course"]+"探索專題")
    plan=dict(brief=intake_rules.brief(text,raw),title=title,courses=linked,stages=stages,extend=extend,base=_stamp(extend) if extend else None,
                revision=uuid.uuid4().hex)
    if raw.get("current_stage"):
        active=stage_name(raw["current_stage"])
        if active not in [s["name"] for s in stages]: raise RuleViolation("目前階段不在建案方案。")
        if any(s.get("completed") and s["name"]==active for s in stages) and any(not s.get("completed") for s in stages):
            raise RuleViolation("請指定仍在進行的階段。")
        plan["current_stage"]=active
    return plan


def validate(x):
    if x["extend"] and _stamp(x["extend"])!=x["base"]:
        raise StaleWrite("原專題或階段有變更，請重新預覽。")
    for c in x["courses"]:
        if c.get("id"):
            current=course_catalog.selection(c["id"])
            if current["course"]!=c["course"]:
                raise StaleWrite("課程資料已變動。")
    for stage in x["stages"]:
        if stage.get('source_docs'):
            from core import formal, uploads
            formal.require()
            for d in stage['source_docs']:
                r=uploads.for_project([d['id']],None,purposes=('專題預覽',))[0]
                if r["uploaded_by"]=="學習平台" and not any(link.get("id") for link in x["courses"]):
                    from core import permissions
                    permissions.require("real:Moodle")
                    permissions.require("read:Moodle:intake_files")
                if r['project_id'] is not None or r['sha256']!=d['sha'] or r['text_status']!='已擷取':raise StaleWrite('附件已異動，請重新分析。')
        for a in stage["areas"]:
            if a.get("assignment"):
                current=course_catalog.selection(a["course_id"],a["assignment"])
                if any(a[k]!=v for k,v in current.items()):
                    raise StaleWrite("作業資料已變動。")


def save(c,pid,x):
    validate(x)
    prior=profile(pid,c)
    areas=prior.get("areas",{})
    stage_outputs=prior.get("stage_outputs",{})
    stage_requirements=prior.get("stage_requirements",{})
    stage_sources=prior.get("stage_sources",{})
    stages=c.execute("SELECT * FROM stages WHERE project_id=?",(pid,)).fetchall()
    existing={r["stage"].casefold():r for r in stages}
    position=max([r["position"] or 0 for r in stages]+[0])
    for row in x["stages"]:
        name=row["name"]
        old=existing.get(name.casefold())
        saved=areas.setdefault(name,[])
        if old and c.execute("SELECT 1 FROM stage_freezes WHERE project_id=? AND stage=?",(pid,name)).fetchone():
            raise RuleViolation("已凍結的階段不能追加繳交區。")
        if old and (old["stage"]!=name or old["completed_at"] or not (row.get("completed") or row["areas"] or row.get("outputs") or row.get("requirements") or row.get("source_docs"))):
            raise RuleViolation("既有階段須未完成、名稱相同並指定新增繳交區。")
        stage_outputs[name]=list(dict.fromkeys(stage_outputs.get(name,[])+row.get("outputs",[])))
        previous=stage_requirements.setdefault(name,[])
        for req in row.get('requirements',[]):
            if req not in previous:previous.append(req)
        if row.get('source_docs'):
            stage_sources.setdefault(name,[]).extend(persist_sources(c,pid,name,row['source_docs']))
        for a in row["areas"]:
            if any(y["name"]==a["name"] or (a.get("assignment") and y.get("assignment")==a["assignment"]
                   and y.get("course_id")==a["course_id"]) for y in saved):
                raise RuleViolation("同階段已存在該繳交區。")
            saved.append(dict(a,uid=uuid.uuid4().hex))
        due=[a["official"][:10] for a in saved if a["official"]]
        if old:
            if old["deadline"]:
                due.append(old["deadline"])
            c.execute("UPDATE stages SET deadline=?,rev=rev+1 WHERE id=?",(min(due,default=None),old["id"]))
        else:
            position+=1
            c.execute("INSERT INTO stages(project_id,stage,deadline,position) VALUES (?,?,?,?)",
                      (pid,name,min(due,default=None),position))
        if row.get("completed"):
            if old and c.execute("SELECT 1 FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",(pid,name)).fetchone():
                raise RuleViolation("既有任務需要依原驗收流程處理，不可由建案補充直接結案。")
            c.execute("UPDATE stages SET completed_at=?,rev=rev+1 WHERE project_id=? AND stage=?",(db.now(),pid,name))
    linked=prior.get("courses",[])
    for row in x["courses"]:
        if row not in linked:
            linked.append(row)
    c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)",
              (f"intake:{pid}",json.dumps(dict(title=x["title"],courses=linked,areas=areas,stage_outputs=stage_outputs,stage_requirements=stage_requirements,stage_sources=stage_sources,revision=x["revision"],brief={**prior.get("brief",{}),**{k:v for k,v in x.get("brief",{}).items() if v or k=="outputs" or k not in prior.get("brief",{})}},extensions=prior.get("extensions",[])+([x.get("brief",{})] if x.get("extend") else [])),ensure_ascii=False)))
    c.execute("INSERT INTO meta(key,value) VALUES (?,?)",("intake-created:"+x["revision"],str(pid)))


def persist_sources(c,pid,stage,docs):
    """Claim selected intake material and preserve a separate original in the project, in the creation transaction."""
    from pathlib import Path
    import hashlib
    result=[]
    for d in docs:
        r=c.execute('SELECT * FROM uploads WHERE id=?',(d['id'],)).fetchone()
        if not r or r['removed_at'] or r['project_id'] not in (None,pid) or r['sha256']!=d['sha'] or r['text_status']!='已擷取':raise StaleWrite('附件範圍已異動。')
        existing=c.execute('SELECT id FROM documents WHERE project_id=? AND stage=? AND sha=? AND filename=?',(pid,stage,r['sha256'],r['original_name'])).fetchone()
        if existing: did=existing['id']
        else:
            data=db.file_path(r['rel_path']).read_bytes()
            if hashlib.sha256(data).hexdigest()!=r['sha256']:raise StaleWrite('附件原始檔案已變更。')
            folder=db.DATA_DIR/'projects'/str(pid)/stage
            path=folder/(uuid.uuid4().hex+Path(r['original_name']).suffix.lower())
            stored=db.store_path(path);folder.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
            dtype='範本' if '範本' in r['original_name'] else '作業要求'
            did=c.execute('INSERT INTO documents(project_id,stage,doc_type,filename,path,text,uploaded_at,source,source_key,sha) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (pid,stage,dtype,r['original_name'],stored,r['text'],db.now(),d['source'],'intake:'+str(d['id']),r['sha256'])).lastrowid
        c.execute('UPDATE uploads SET project_id=?,document_id=coalesce(document_id,?) WHERE id=?',(pid,did,d['id']))
        result.append(dict(document_id=did,name=r['original_name'],source=d['source'],sha=r['sha256']))
    return result
