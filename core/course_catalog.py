"""One interactive Moodle 3.5 web session, scoped to course discovery."""
import os
import re
import secrets
import threading
import time
from datetime import datetime
from urllib.parse import urljoin, urlsplit, parse_qs, unquote

from core import connectors
from core.tx import RuleViolation
import db

_lock=threading.RLock()
_session=None
_prompt=None
_paths={"/", "/index.php","/my/","/my/index.php","/my/courses.php","/login/index.php",
        "/user/profile.php","/course/view.php","/course/info.php","/mod/assign/view.php"}


def _access():
    if os.getenv("TEAMLEAD_UAT"):
        from core import station_tools
        station_tools.access("Moodle")
        if os.getenv("MOODLE_URL")!=station_tools.SITE:
            raise RuleViolation("測試站只允許校方固定網址。")
        ok,why=True,None
    else:
        ok,why=connectors.can_send("Moodle")
    if not ok:
        raise RuleViolation(why)
    url=os.environ.get("MOODLE_URL","").rstrip("/")
    u=urlsplit(url)
    if (u.scheme!="https" or not u.hostname or u.netloc!=u.hostname or u.query or u.fragment
            or u.path not in ("","/moodleset","/moodle") or not u.hostname.isascii()
            or not all(c.isalnum() or c in ".-" for c in u.hostname)):
        raise RuleViolation("請指定本人已核准的 Moodle HTTPS 站點。")
    row=db.query("""SELECT i.rev,p.id FROM integrations i JOIN permissions p ON p.scope='real:Moodle'
         WHERE i.platform='Moodle' AND p.resource='*' AND p.revoked_at IS NULL ORDER BY p.id DESC LIMIT 1""")
    if not row:
        raise RuleViolation("缺少本人核准的 Moodle 連線範圍。")
    return url,row[0]["rev"],row[0]["id"]


def official(raw):
    """Never substitute the working day for the actual midnight deadline."""
    date=re.findall(r"(\d{4})\s*[年/-]\s*(\d{1,2})\s*[月/-]\s*(\d{1,2})",raw or "")
    clock=re.findall(r"(\d{1,2}):(\d{2})",raw or "")
    if len(date)!=1 or len(clock)>1 or re.search(r"上午|下午|\b(?:AM|PM)\b",raw or "",re.I):
        return ""
    try:
        return datetime(*map(int,date[0]+(clock[0] if clock else ()))).isoformat(timespec="minutes")[:16 if clock else 10]
    except ValueError:
        return ""


class Restricted:
    def __init__(self,session,bound):
        self.s=session
        session.trust_env=False
        self.bound=bound
        from core import formal
        self.expires=time.monotonic()+(8*3600 if formal.enabled() else 600)
        self.max_requests=120 if formal.enabled() else 60
        self.posted=False
        self.count=0

    def check(self):
        if time.monotonic()>=self.expires or _access()!=self.bound:
            raise RuleViolation("授權異動或登入逾時。請結束並重新啟動專用視窗。")

    def teacher_file(self,url):
        from core import formal, permissions, uploads
        formal.require()
        permissions.require("read:Moodle:intake_files")
        self.check()
        base=self.bound[0]
        u=urlsplit(url); b=urlsplit(base)
        path=unquote(u.path)
        prefix=b.path+"/pluginfile.php/"
        if (u.scheme!=b.scheme or u.netloc!=b.netloc or not path.startswith(prefix)
                or u.fragment or "\\" in path or any(x in (".","..") for x in path.split("/"))
                or any(ord(c)<32 for c in path) or set(parse_qs(u.query,keep_blank_values=True))-{"forcedownload"}
                or not re.fullmatch(r"\d+/(?:mod_assign/(?:introattachment|intro)|mod_forum/(?:attachment|post))/(?:[^/]+/)*[^/]+",path[len(prefix):])):
            raise RuleViolation("附件連結不屬於老師的作業說明或公告檔案範圍。")
        from pathlib import PurePosixPath
        name=PurePosixPath(path).name
        if PurePosixPath(name).suffix.lower() not in (".docx",".pptx",".pdf",".txt",".md",".csv"):
            raise RuleViolation("不支援此附件格式。")
        self.count+=1
        if self.count>self.max_requests: raise RuleViolation("已達本次 Moodle 保護性請求上限。")
        with self.s.request("GET",url,allow_redirects=False,stream=True,timeout=30) as r:
            ctype=r.headers.get("Content-Type","").lower()
            if r.status_code!=200 or not ctype or "text/html" in ctype or "application/xhtml" in ctype:
                raise RuleViolation("附件未能直接讀取（不跟隨轉址或登入頁）。")
            buf=bytearray()
            for block in r.iter_content(65536):
                buf.extend(block)
                if len(buf)>uploads.MAX_BYTES: raise RuleViolation("附件超過大小限制。")
            self.check(); permissions.require("read:Moodle:intake_files")
            return bytes(buf)

    def get(self,url,**kw):
        return self.read("GET",url,kw)

    def post(self,url,**kw):
        if self.posted or url!=self.bound[0]+"/login/index.php":
            raise RuleViolation("只允許一次登入。")
        self.posted=True
        return self.read("POST",url,kw)

    def read(self,method,url,kw):
        from bs4 import BeautifulSoup
        base=self.bound[0]
        for _ in range(5):
            self.check()
            path=urlsplit(url).path[len(urlsplit(base).path):]
            forum=path in ("/mod/forum/view.php","/mod/forum/discuss.php") and getattr(self,"news",False) and method=="GET"
            if (not url.startswith(base+"/") or (path not in _paths and not forum) or "\\" in url or
                set(parse_qs(urlsplit(url).query,keep_blank_values=True))-({"testsession","id","section","redirect","home"}|({"d"} if forum else set()))):
                raise RuleViolation("頁面超出唯讀範圍，已停止。")
            self.count+=1
            if self.count>self.max_requests:
                raise RuleViolation("本次登入已達保護性請求上限，請結束本次讀取。")
            from contextlib import nullcontext
            lane=nullcontext()
            if os.getenv("TEAMLEAD_UAT"):
                from core import station_tools
                lane=station_tools.transport("Moodle")
            with lane, self.s.request(method,url,allow_redirects=False,stream=True,**kw) as r:
                if r.status_code in (301,302,303,307,308):
                    if method=="POST" and r.status_code not in (302,303):
                        raise RuleViolation("拒絕重新傳送登入資料。")
                    redirect=urljoin(url,r.headers["Location"])
                    if urlsplit(redirect).path[len(urlsplit(base).path):] not in ("/","/index.php","/my/","/my/index.php","/login/index.php"):
                        raise RuleViolation("拒絕超出登入流程的重新導向。")
                    url=redirect
                    method,kw="GET",dict(timeout=20)
                    continue
                if r.status_code!=200 or "text/html" not in r.headers.get("Content-Type","").lower():
                    raise RuleViolation("網站未提供可讀取的 HTML 頁面。")
                buf=bytearray()
                for block in r.iter_content(65536):
                    buf.extend(block)
                    if len(buf)>4194304:
                        raise RuleViolation("課程頁過大，已停止。")
                r._content=bytes(buf)
                r._content_consumed=True
                self.check()
                if path=="/login/index.php" and not self.posted:
                    doc=BeautifulSoup(r.text,"html.parser")
                    form=doc.select_one('form[method="post" i] input[name=password]')
                    if (not form or not form.find_parent("form").select_one("input[name=username]") or doc.select_one('[name*=captcha i], iframe[src*=captcha i], [autocomplete=one-time-code]') or urljoin(url,form.find_parent("form").get("action",""))!=base+"/login/index.php"):
                        raise RuleViolation("登入頁與核准的表單不符，未送出。")
                if self.posted and ("/login/index.php" in r.url or
                    BeautifulSoup(r.text,"html.parser").select_one("input[type=password], input[autocomplete=one-time-code]") or
                    (not getattr(self,"authenticated",False) and not re.search(r"/login/logout[.]php", r.text))):
                    raise RuleViolation("登入未完成，請回到學校網頁處理。")
                self.authenticated=self.posted
                return r
        raise RuleViolation("轉址過多，已停止。")


def _names(files):
    return [x["name"][:160] for x in files[:30] if x.get("name")]


def close():
    global _session
    with _lock:
        if _session:
            _session["guard"].s.cookies.clear()
            _session["guard"].s.close()
        _session=None
    return {"closed":True}


def _start(credentials=None):
    global _prompt,_session
    bound=_access()
    if not _prompt and credentials is None:
        raise RuleViolation("請使用本人授權的單次唯讀啟動器。一般站台與展示模式不取得帳密。")
    import moodle
    import requests
    prompt,_prompt=_prompt,None
    guard=Restricted(requests.Session(),bound)
    try:
        client=moodle.Moodle(session=guard,credentials=credentials if credentials is not None else prompt())
        try:
            client.login()
        finally:
            client.user=client.pwd=""
        rows=[]
        for c in client.courses(dashboard_only=True):
            if c["id"]>1:
                rows.append(dict(id=c["id"],course=moodle.clean_name(c["name"])[:120],
                                 term_label=moodle.term_of(c["name"]),teacher="",origin="Moodle 網頁"))
        guard.check()
        if not rows:
            raise RuleViolation("已嘗試讀取但無法辨識課程，請核對本人儀表板，不能推斷沒有修課。")
        # The browser can inspect the real catalogue. Only opaque handles and aliases
        # are accepted by the synthetic project creation and confirmation paths.
        lookup={}
        if os.getenv("TEAMLEAD_UAT"):
            from core.station_tools import handle
            for row in rows:
                key=handle()
                lookup[key]=row["id"]
                row.update(id=key,alias=f"測試課程 {key:012x}",origin="Moodle 真實唯讀")
        _session=dict(guard=guard,client=client,courses=rows,choices={},lookup=lookup,assignments={},forums={},owner=secrets.token_hex(32) if credentials else None)
        def expire():
            with _lock:
                if _session and _session["guard"] is guard:
                    close()
        timer=threading.Timer(max(0,guard.expires-time.monotonic()),expire)
        timer.daemon=True
        timer.start()
    except Exception:
        guard.s.cookies.clear()
        guard.s.close()
        raise


def discover(course=None,assignment=None,owner=None,news=False):
    with _lock:
        if _session and _session.get("owner") and owner!=_session["owner"]:
            raise RuleViolation("請回到原登入分頁或結束舊連線後重新登入。")
        try:
            if not _session:
                if course is not None:
                    raise RuleViolation("請先由本人開啟課程清單。")
                _start()
            s=_session
            s["guard"].check()
            if course is None:
                return dict(courses=s["courses"],source="Moodle 網頁候選，請與本人儀表板核對")
            row=next((c for c in s["courses"] if c["id"]==course),None)
            if not row:
                raise RuleViolation("未列在本次課程候選。")
            client=s["client"]
            if course not in s["choices"]:
                if assignment is not None:
                    raise RuleViolation("請先選取課程。")
                actual=s["lookup"].get(course,course)
                row["teacher"]=client.teacher(actual)[:120]
                items=client.items(actual)
                import moodle
                s["forums"][course]=[i["cmid"] for i in items if i["type"]=="forum" and moodle.is_news(i["name"])]
                s["choices"][course]=[dict(assignment=i["cmid"],name=i["name"][:120]) for i in items if i["type"]=="assign"]
                if s["lookup"]:
                    from core.station_tools import handle
                    for i,a in enumerate(s["choices"][course],1):
                        key=handle()
                        s["assignments"][key]=a["assignment"]
                        a.update(assignment=key,alias=f"測試繳交區 {i}")
            areas=s["choices"][course]
            if news:
                if not s["owner"] or assignment is not None:
                    raise RuleViolation("限本人選定課程的公告。")
                from core import formal
                cache=s.setdefault('intake_news',{}) if formal.enabled() else {}
                cached=cache.get(course)
                if cached and time.monotonic()-cached[0]<60:return dict(posts=cached[1],coverage=cached[2])
                posts=[]
                s["guard"].news=True
                try:
                    coverage=[]
                    for forum in s["forums"][course]:
                        for item in client.news(forum):
                            posts.append(dict(title=item["title"][:160],date=item["date"][:90],
                                              text=item["text"][:1500],files=_names(item["files"])))
                            from core import formal
                            if formal.enabled():
                                key=str(item['d'])
                                posts[-1].update(key=key,text=item['text'][:30000])
                                s.setdefault('teacher_files',{})[(course,'news:'+key)]=item['files']
                        coverage.append(getattr(client,"news_coverage","僅檢查公告區首頁"))
                    s["guard"].check()
                    label="、".join(dict.fromkeys(coverage))
                    if formal.enabled():cache[course]=(time.monotonic(),posts,label)
                    return dict(posts=posts,coverage=label)
                finally:
                    s["guard"].news=False
            if assignment is not None:
                a=next((x for x in areas if x["assignment"]==assignment),None)
                if not a:
                    raise RuleViolation("此作業不在所選課程。")
                detail=client.assignment(s["assignments"].get(assignment,assignment))
                a.update(official=official(detail["due"]),deadline_text=detail["due"][:150],
                         description=detail["text"][:1200],attachments=len(detail["files"]),files=_names(detail["files"]))
                if __import__('core.formal',fromlist=['enabled']).enabled():
                    s.setdefault("teacher_files",{})[(course,assignment)]=detail["files"]
                    s.setdefault("assignment_text",{})[(course,assignment)]=detail["text"]
            s["guard"].check()
            return dict(course=row,areas=areas,news=bool(s["forums"][course]))
        except RuleViolation:
            close()
            raise
        except Exception:
            close()
            raise RuleViolation("登入或讀取中止。請核對登入頁、權限及平台狀態，不會自動重試。") from None


def selection(cid,aid=None):
    with _lock:
        if not _session or cid not in _session["choices"]:
            raise RuleViolation("課程選取已失效。")
        _session["guard"].check()
        row=next(x for x in _session["courses"] if x["id"]==cid)
        if aid is None:
            if _session["lookup"]:
                return dict(id=cid,course=row["alias"],teacher="",term_label="",origin="Moodle 真實唯讀 · 合成代稱")
            return dict(row)
        a=next((x for x in _session["choices"][cid] if x["assignment"]==aid and "official" in x),None)
        if not a:
            raise RuleViolation("請先讀取所選作業。")
        if _session["lookup"]:
            return dict(assignment=aid,name=a["alias"],official="")
        from core import formal
        keys=("assignment","name","official","description","files","deadline_text") if formal.enabled() else ("assignment","name","official")
        result={k:a[k] for k in keys if k in a}
        if formal.enabled():
            description=_session.get("assignment_text",{}).get((cid,aid))
            if description:
                result["description"]=description
        return result


def intake_sources(course, key, owner, *, download=False):
    """Only links previously observed in the selected assignment intro / first announcement."""
    from core import formal, permissions, uploads
    import hashlib
    formal.require()
    with _lock:
        s=_session
        if not s or owner!=s['owner'] or course not in s['choices']:
            raise RuleViolation('課程連線已失效。')
        s['guard'].check()
        text=s.get('assignment_text',{}).get((course,key),'')
        rows=[]; errors=[]
        links=s.get('teacher_files',{}).get((course,key),[])
        if download:
            permissions.require('read:Moodle:intake_files')
            cache=s.setdefault('intake_cache',{})
            for f in links[:6]:
                try:
                    url=f['url']
                    # Reuse downloaded bytes within this login; verify authorization on each call.
                    u=cache.get(url)
                    if u:
                        row=uploads._row(u)
                        if row['project_id'] is not None or row['removed_at']: u=None
                    if not u:
                        data=s['guard'].teacher_file(url)
                        # OOXML decompression limit before passing data to a document parser.
                        if urlsplit(url).path.lower().endswith(('.docx','.pptx')):
                            import io,zipfile
                            with zipfile.ZipFile(io.BytesIO(data)) as z:
                                infos=z.infolist()
                                if len(infos)>5000 or sum(x.file_size for x in infos)>80*1024*1024:
                                    raise RuleViolation('附件解壓大小超出限制。')
                        sha=hashlib.sha256(data).hexdigest()
                        from pathlib import PurePosixPath
                        name=PurePosixPath(unquote(urlsplit(url).path)).name
                        old=db.query("SELECT id FROM uploads WHERE project_id IS NULL AND purpose='專題預覽' AND uploaded_by='學習平台' AND removed_at IS NULL AND sha256=? AND original_name=?",(sha,name))
                        u=old[0]['id'] if old else uploads.save(data,name,'專題預覽',by='學習平台')['upload_id']
                        cache[url]=u
                    r=uploads._row(u)
                    if r['text_status']!='已擷取': raise RuleViolation('無法擷取附件文字。')
                    rows.append(r)
                except Exception:
                    errors.append(str(f.get('name','附件'))[:160]+'：未讀取或格式不支援')
            if len(links)>6: errors.append('附件超出單項讀取上限，剩餘附件未分析。')
        return dict(text=text,rows=rows,errors=errors)
