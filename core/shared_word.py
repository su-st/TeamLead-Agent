"""共編 Word 逐章追蹤。只記錄章名、對應、指紋與觀察時間，無模型與外部傳輸。"""
import hashlib
import io
import json
import os
import re
import secrets
import zipfile
from datetime import datetime

import db
import review_tools as rt
from core import confirmations, integrations, word_source
from core.tx import RuleViolation, StaleWrite, read, transaction

SOURCE="共編 Word 單檔"
SCOPE="read:共編文件"


def _scope(pid,stage):
    return f"{pid}:{stage}"


def _current(c,pid,stage):
    current={}
    for r in c.execute("SELECT id,detail FROM integration_events WHERE platform=? AND kind=? ORDER BY id",
                       (SOURCE,_scope(pid,stage))):
        item=json.loads(r["detail"])
        current[item["series"]]=dict(item,rev=r["id"])
    return current


def _save(c,pid,stage,item):
    integrations._event(c,SOURCE,_scope(pid,stage),{k:v for k,v in item.items() if k!="rev"},simulated=False)


def _granted(c,item):
    return item["active"] and bool(c.execute(
        "SELECT 1 FROM permissions WHERE scope=? AND resource=? AND revoked_at IS NULL "
        "AND (expires_at IS NULL OR expires_at>?)",(SCOPE,item["resource"],db.now())).fetchone())


def _revoke(c,item):
    c.execute("UPDATE permissions SET revoked_at=?, revoked_by='組長' WHERE scope=? AND resource=? "
              "AND revoked_at IS NULL",(db.now(),SCOPE,item["resource"]))


def _check(c,p):
    if os.getenv("TEAMLEAD_FORMAL")!="1":
        raise RuleViolation("只限正式個人工作區。")
    stage=c.execute("SELECT * FROM stages WHERE project_id=? AND stage=?",(p["pid"],p["stage"])).fetchone()
    if not stage or stage["completed_at"] or not stage["tasks_confirmed_at"]:
        raise RuleViolation("請選擇已定案分工、尚未結束的階段。")
    rows=_current(c,p["pid"],p["stage"])
    old=rows.get(p["series"])
    if (old and (not old["active"] or old["resource"]!=p["previous"])) or (not old and p["previous"]):
        raise StaleWrite("追蹤來源已變更，請重新選擇。")
    for item in rows.values():
        if item["active"] and item["series"]!=p["series"] and item["identity"]==p["identity"]:
            raise RuleViolation("此文件已在追蹤中。")
    return old


def propose(pid,stage,path,replace=None):
    if os.getenv("TEAMLEAD_FORMAL")!="1":
        raise RuleViolation("只限正式個人工作區。")
    target=word_source.location(path)
    with read() as c:
        old=next((x for x in _current(c,pid,stage).values() if x["rev"]==replace and x["active"]),None)
    if replace and not old:
        raise StaleWrite("來源已更新，請重新整理。")
    series=old["series"] if old else secrets.token_hex(10)
    resource="word:"+secrets.token_hex(16)
    try:
        identity=word_source.single(target)
        token=word_source.protect(target,resource)
    except OSError:
        raise RuleViolation("無法驗證本機檔案或加密路徑。") from None
    p=dict(pid=pid,stage=stage,series=series,resource=resource,token=token,identity=identity,
           scope=[stage,series],previous=old["resource"] if old else None,name=target.name)
    with read() as c:
        _check(c,p)
    summary=(f"將 {old['name']} 切換為 " if old else "授權排程唯讀 ")+target.name
    return {"confirmation_id":confirmations.request("word.follow",summary,p,project_id=pid,source_entry="任務頁",
        impact=[stage+" · 只讀指定的本機同步文件，核准時及既有排程檢查時讀取。",
                "只保存加密路徑、章名、對應與摘要指紋，不送模型，不代表提交或驗收。",
                "切換成功才停止舊檔，歷次紀錄保留。" if old else "可隨時停止追蹤。"])}


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _chapters(data):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from file_reader import docx_view
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if len(z.infolist())>3000 or sum(i.file_size for i in z.infolist())>90*1024**2:
            raise RuleViolation("文件解壓後過大。")
    doc=Document(io.BytesIO(docx_view(data)))
    chunks=[]
    title="開頭"
    body=[]
    def flush():
        if body or title!="開頭":
            chunks.append(dict(title=title,text="\n".join(body)))
    for elem in doc.element.body.iterchildren():
        if elem.tag.endswith("}p"):
            p=Paragraph(elem,doc)
            text=p.text.strip()
            if not text:
                continue
            style=p.style.name if p.style else ""
            if style.lower().startswith(("heading ","標題 ")) or (len(text)<=40 and rt.CHAPTER.match(text)):
                flush()
                title=text[:160]
                body=[]
            else:
                body.append(text)
        elif elem.tag.endswith("}tbl"):
            for row in Table(elem,doc).rows:
                body.append(" | ".join(dict.fromkeys(cell.text.strip() for cell in row.cells)))
    flush()
    if not chunks or len(chunks)>250:
        raise RuleViolation("找不到可讀章節或章節超過 250 個。")
    return chunks


def _assign(ch,tasks):
    hit,_=rt.map_report([ch],tasks)
    title=ch["title"]
    text=ch["text"]
    reasons={}
    for t in tasks:
        code=t["code"]
        fields=" ".join(t[k] or "" for k in ("name","description","deliverable"))
        why=[]
        if code and re.search(r"(?<![a-zA-Z0-9])"+re.escape(code)+r"(?![a-zA-Z0-9])",title,re.I):
            why.append("章名含任務編號")
        if code in hit:
            why.append("章號或章名符合分工")
        if len(t["name"])>=3 and t["name"] in title:
            why.append("章名含任務名稱")
        if title!="開頭" and len(title)>=3 and title in fields:
            why.append("分工提及本章")
        for key in ("name","deliverable"):
            phrase=(t[key] or "").strip()
            if len(phrase)>=4 and phrase in text:
                why.append("內文符合任務名稱或預期成果")
                break
        if why:
            reasons[t["id"]]=code+" "+ "、".join(why)
    if len(reasons)==1:
        return list(reasons),next(iter(reasons.values()))
    return [],"多個候選，請核對："+"；".join(reasons.values()) if reasons else "沒有明確的分工線索"


def _analyse(data,prior,tasks):
    chunks=_chapters(data)
    old={s["key"]:s for s in prior}
    valid={t["id"] for t in tasks}
    sections=[]
    seen={}
    now=db.now()
    for ch in chunks:
        label=" ".join(ch["title"].split()).casefold()
        seen[label]=seen.get(label,0)+1
        key=_digest(label+"#"+str(seen[label]))
        prev=old.get(key)
        ids,reason=_assign(ch,tasks)
        manual=False
        if prev and prev["manual"] and not prev["ids"]:
            manual,ids,reason=True,[],"本人排除"
        if prev and prev["ids"] and set(prev["ids"])<=valid:
            if prev["manual"] or ids==prev["ids"] or (not ids and not reason.startswith("多個候選")):
                ids=prev["ids"]
                manual=prev["manual"]
                reason="本人確認" if manual else prev["reason"]
            else:
                ids,reason=[],"新線索與原對應衝突，請核對"
        if sum(" ".join(x["title"].split()).casefold()==label for x in chunks)>1 and not (
                manual and prev["sha"]==_digest(ch["text"])):
            ids,reason,manual=[],"同名章節，請核對",False
        sha=_digest(ch["text"])
        sections.append(dict(key=key,title=ch["title"],ids=ids,reason=reason,manual=manual,sha=sha,
                             chars=len(ch["text"].strip()),first=prev["first"] if prev else now,
                             changed=(now if prev["sha"]!=sha else prev["changed"]) if prev else None))
    present={s["key"] for s in sections}
    for prev in prior:
        if prev["key"] not in present and (prev["ids"] or prev.get("missing")):
            sections.append(dict(prev,ids=[],manual=False,reason="章節已移除或改名，請核對新版",missing=True))
    return sections


def _read_file(item,authorize):
    try:
        path=word_source.restore(item["token"],item["resource"])
        data,mtime,digest=word_source.single(path,item["identity"],authorize)
        return data,datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),digest
    except RuleViolation:
        raise
    except Exception:
        raise RuleViolation("無法核對文件身分或讀取同步檔，請檢查檔案。") from None


def _parse(data,prior,tasks):
    try:
        return _analyse(data,prior,tasks)
    except RuleViolation:
        raise
    except Exception:
        raise RuleViolation("Word 未同步完成、受保護或無法解析，保留原追蹤來源。") from None


def _verify(p):
    with read() as c:
        _check(c,p)


def _activate(p,by):
    import progress
    pid,stage=p["pid"],p["stage"]
    with progress.check_lock,transaction() as c:
        confirmations.guard(c)
        old=_check(c,p)
        c.execute("INSERT INTO permissions(scope,resource,granted_by,granted_at,note) VALUES(?,?,?,?,?)",
                  (SCOPE,p["resource"],by,db.now(),"單檔共編追蹤"))
        item=dict(p,active=True)
        def authorized():
            confirmations.guard(c)
            if not _granted(c,item):
                raise RuleViolation("文件未授權。")
        data,modified,sha=_read_file(item,authorized)
        tasks=c.execute("SELECT * FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",
                        (pid,stage)).fetchall()
        if not tasks:
            raise RuleViolation("請先設定有效分工。")
        sections=_parse(data,old["sections"] if old else [],tasks)
        history=[] if not old else old["history"]+[dict(name=old["name"],first=old["first"],until=db.now())]
        item.update(sections=sections,history=history,first=db.now(),checked=db.now(),modified=modified,sha=sha,error="")
        if old:
            _revoke(c,old)
        _save(c,pid,stage,item)
        return dict(sections=len(sections),unmapped=sum(not s["ids"] for s in sections))


def _done(p,row):
    return bool(db.query("SELECT id FROM permissions WHERE scope=? AND resource=?",(SCOPE,p["resource"])))


confirmations.register("word.follow",label="共編文件單檔唯讀授權",check=_verify,execute=_activate,done=_done)



def public(c,pid,stage):
    docs=[]
    for item in _current(c,pid,stage).values():
        doc={k:item[k] for k in ("rev","name","active","history","first","modified","checked","error")}
        doc["granted"]=_granted(c,item)
        doc["sections"]=[{k:v for k,v in s.items() if k!="sha"} for s in item["sections"]]
        docs.append(doc)
    return docs


def manage(pid,stage,op,rev=None,path=None,key=None,ids=None):
    import progress
    if os.getenv("TEAMLEAD_FORMAL")!="1":
        raise RuleViolation("只限正式個人工作區。")
    if op=="propose":
        return propose(pid,stage,path,rev)
    with progress.check_lock,transaction() as c:
        item=next((x for x in _current(c,pid,stage).values() if x["rev"]==rev and x["active"]),None)
        if not item:
            raise StaleWrite("來源已變更，請重新整理。")
        if op=="test":
            def authorized():
                if not _granted(c,item):
                    raise RuleViolation("單檔授權已失效。")
            authorized()
            data,modified,digest=_read_file(item,authorized)
            try:
                count=len(_chapters(data))
            except RuleViolation:
                raise
            except Exception:
                raise RuleViolation("無法解析 Word，請確認文件已同步完成且未加密。") from None
            authorized()
            return dict(checked=db.now(),modified=modified,sections=count,changed=digest!=item["sha"])
        if op=="stop":
            _revoke(c,item)
            item["active"]=False
        elif op=="map":
            section=next((s for s in item["sections"] if s["key"]==key),None)
            valid={t[0] for t in c.execute("SELECT id FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",
                                         (pid,stage))}
            if not section or (section.get("missing") and ids) or not set(ids)<=valid or not _granted(c,item):
                raise RuleViolation("章節、權限或任務不符。")
            section.update(ids=sorted(set(ids)),manual=True,reason="本人確認" if ids else "本人排除")
        else:
            raise RuleViolation("未知操作。")
        _save(c,pid,stage,item)
        return {"ok":True}


def _refresh(pid,stage,item,tasks):
    # 與停止追蹤、撤權及版本切換序列化；讀取前重新核對精確授權。
    with transaction() as c:
        def authorized():
            if not _granted(c,item):
                raise RuleViolation("單檔讀取授權已失效。")
        try:
            authorized()
            data,modified,sha=_read_file(item,authorized)
            task_state=_digest(str([(t["id"],t["code"],t["name"],t["description"],t["deliverable"]) for t in tasks]))
            if sha!=item["sha"] or item.get("task_state")!=task_state:
                item["sections"]=_parse(data,item["sections"],tasks)
            item.update(modified=modified,sha=sha,checked=db.now(),error="",task_state=task_state)
        except RuleViolation as exc:
            item.update(error=str(exc),checked=db.now())
        _save(c,pid,stage,item)


def apply(pid,stage,tasks,current):
    with read() as c:
        active=[x for x in _current(c,pid,stage).values() if _granted(c,x)]
    sections={}
    for item in active:
        _refresh(pid,stage,item,tasks)
        for s in item["sections"]:
            for tid in s["ids"]:
                info=sections.setdefault(tid,[])
                info.append((item,s))
    for t in tasks:
        parts=sections.get(t["id"])
        if not parts:
            continue
        info=current[t["code"]]
        if any(doc["error"] for doc,s in parts):
            info["shared_unknown"]=True
            continue
        info["sections"]=[dict(series=doc["series"],key=s["key"],sha=s["sha"],first=s["first"],
                              changed=s["changed"],chars=s["chars"]) for doc,s in parts]
        info["section_sha"]=_digest("|".join(sorted(s["key"]+s["sha"] for doc,s in parts)))[:16]
        info["sha"]=_digest(info["sha"]+info["section_sha"])[:16]
        info["section_date"]=max(s["changed"] or s["first"] for doc,s in parts)[:10]
        info["section_empty"]=not any(s["chars"] for doc,s in parts)
        info["files"].extend(sorted({doc["name"] for doc,s in parts}))
        info["chars"]+=sum(s["chars"] for doc,s in parts)
        info["cloud_uploaded_at"]=None
