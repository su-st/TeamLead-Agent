"""本機本人選檔。只留來源指紋與任務關聯，不授權讀路徑，也不當成交件。"""
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

import db
import review_tools as rt
from core import folder_watch, integrations, uploads
from core.tx import RuleViolation, transaction
from file_reader import read_text

SOURCE = "本人選檔追蹤"


def _scope(pid, stage):
    return f"{pid}:{stage}"


def _latest(c, pid, stage):
    rows = c.execute("SELECT id, detail FROM integration_events WHERE platform=? AND kind=? "
                     "AND simulated=0 ORDER BY id", (SOURCE, _scope(pid, stage)))
    current = {}
    for row in rows:
        item = json.loads(row["detail"])
        current[item["key"]] = dict(item, rev=row["id"])
    return current


def _unique_match(name, text, folder, tasks):
    # 明確編號優先。線別或負責人與內容互相衝突時不代選。
    def codes(s):
        return {t["id"] for t in tasks if t["code"] and re.search(
            r"(?<![a-z0-9])"+re.escape(t["code"])+r"(?![a-z0-9])", s, re.I)}
    def names(s):
        return {t["id"] for t in tasks if len(t["name"].strip()) >= 3 and t["name"] in s}
    direct = codes(name) | names(name)
    body = codes(text) | names(text)
    line = [t for t in tasks if folder and t["line"] and rt.safe_name(t["line"]) == folder]
    owner = [t for t in tasks if any(len(a)>=2 and (a==folder or a in name)
                                    for a in db.split_refs(t["assignee"] or ""))]
    candidates = []
    for group in (line, owner):
        if group:
            match = set()
            for key in {t["line"] for t in group}:
                match.update(rt.guess_tasks(name, key, group))
            candidates.append({t["id"] for t in group if t["code"] in match})
    clues = [x for x in (direct, body, *candidates) if x]
    result = set.intersection(*clues) if clues else set()
    return sorted(result) if len(result)==1 else []


def record(pid, stage, filename=None, folder="", data=None, modified=None, task_ids=None, stop=None, change=None):
    if os.getenv("TEAMLEAD_FORMAL") != "1":
        raise RuleViolation("僅限正式個人工作區。")
    import progress
    if not (stop or change):
        if not data or len(data)>uploads.MAX_BYTES or Path(filename).suffix.lower() not in rt.SUPPORTED:
            raise RuleViolation("請選擇支援的非空白交件檔案。")
        if filename.startswith(folder_watch.TEMP_PREFIX) or filename.lower().endswith(folder_watch.TEMP_SUFFIX):
            raise RuleViolation("請勿使用暫存檔。")
        key = folder_watch._key((folder+"/"+filename).casefold())
        digest = hashlib.sha256(data).hexdigest()
        if modified is not None:
            try:
                modified = datetime.fromtimestamp(modified/1000).isoformat(timespec="seconds")
            except (ValueError, OSError, OverflowError):
                raise RuleViolation("修改時間無效。") from None
        try:
            text = (read_text(filename, data) or "")[:200000]
        except Exception:
            text = ""
    with progress.check_lock, transaction() as c:
        st=c.execute("SELECT * FROM stages WHERE project_id=? AND stage=?", (pid,stage)).fetchone()
        if not st or (st["completed_at"] and not stop):
            raise RuleViolation("此階段不存在或已結束。")
        latest=_latest(c,pid,stage)
        if stop:
            old=next((x for x in latest.values() if x["rev"]==stop and x.get("active")),None)
            if not old:
                raise RuleViolation("追蹤來源已更新或已停止，請重新整理。")
            integrations._event(c,SOURCE,_scope(pid,stage),dict(key=old["key"],active=False),simulated=False)
            return {"stopped":True}
        tasks=c.execute("SELECT * FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",
                        (pid,stage)).fetchall()
        valid={t["id"] for t in tasks}
        ids=sorted(set(task_ids or []))
        if ids and not set(ids)<=valid:
            raise RuleViolation("請只選本階段有效任務。")
        if change:
            source=next((x for x in latest.values() if x["rev"]==change and x["active"]),None)
            if not source or not ids:
                raise RuleViolation("請選擇有效任務，來源若已更新請重新整理。")
            source.pop("rev")
            integrations._event(c,SOURCE,_scope(pid,stage),dict(source,task_ids=ids,manual=True),simulated=False)
            return {"task_ids":ids}
        old=latest.get(key,{})
        if not old.get("active"):
            old={}
        if not ids:
            guess=_unique_match(filename,text,folder,tasks)
            if old:
                previous=old["task_ids"]
                if set(previous)<=valid and (old["manual"] or not guess or set(guess)<=set(previous)):
                    ids=previous
            else:
                ids=guess
        if not ids:
            return {"needs_choice":True}
        now=db.now()
        changed=bool(old and old["sha"]!=digest)
        item=dict(active=True,key=key,filename=filename,folder=folder,task_ids=ids,sha=digest,
                  modified=modified,first=old.get("first",now),seen=now,
                  changed_at=now if changed else old.get("changed_at"),
                  chars=len(text.strip()),manual=bool(task_ids) or old.get("manual",False))
        if old and all(old[k]==item[k] for k in ("sha","modified","task_ids","manual")):
            return {"state":"內容與對應未變", "task_ids":ids}
        integrations._event(c,SOURCE,_scope(pid,stage),item,simulated=False)
        return {"state":"內容已變更" if changed else "已記錄", "task_ids":ids}


def evidence(c,pid,stage):
    files=[x for x in _latest(c,pid,stage).values() if x["active"]]
    versions={}
    for v in c.execute("SELECT dt.task_id,v.created_at,v.sha256,v.id FROM deliverable_versions v "
                       "JOIN deliverables d ON d.id=v.deliverable_id JOIN stages s ON s.id=d.stage_id "
                       "JOIN deliverable_tasks dt ON dt.deliverable_id=d.id JOIN tasks t ON t.id=dt.task_id "
                       "WHERE d.project_id=? AND s.stage=? AND t.project_id=d.project_id AND t.stage=s.stage "
                       "AND t.removed_at IS NULL AND d.status<>'已取消' ORDER BY v.id",(pid,stage)):
        versions[v["task_id"]]=dict(v)
    return files,versions


def snapshot(pid,stage,tasks,current):
    from core.tx import read
    with read() as c:
        files,versions=evidence(c,pid,stage)
    for t in tasks:
        info=current[t["code"]]
        found=sorted((x for x in files if t["id"] in x["task_ids"]),key=lambda x:x["key"])
        version=versions.get(t["id"])
        if not found and not version:
            continue
        digests=[x["sha"] for x in found]
        if version:
            digests.append(version["sha256"])
        info.update(files=[x["filename"] for x in found],chars=sum(x["chars"] for x in found),
                    sha=hashlib.sha256("|".join(digests).encode()).hexdigest()[:16],
                    modified=max((x["modified"] or "" for x in found),default=""),
                    has_ipynb=any(x["filename"].lower().endswith(".ipynb") for x in found),
                    observations=[{k:x[k] for k in ("key","first","modified","seen","changed_at","sha")} for x in found],
                    submitted_at=version["created_at"] if version else None,cloud_uploaded_at=None)
