"""專題的建立與管理（新核心）：從文字預覽辨識、經統一確認建立、學期與釘選、成員異動的影響。

- 預覽只用程式規則辨識（課程、老師、個人或小組、截止日、學期、是否為課程），不把貼上的文字送外部模型。
  辨識不到的欄位列在 unknown，不猜。附件（D4）一樣用程式規則辨識，來源標出是哪個附件。學習平台課程來源在 D5 接上（course_ids 先回報不支援）
  建立專題時，預覽用的附件會加入新專題的課程文件
- 建立一律經過統一確認（project.create）：預覽就是一個待確認，核准才建立。改了內容要重新預覽（確認內容不能改）
- 成員異動帶版本檢查，回報會受影響的任務（被移出的成員還負責哪些任務）。歷史負責紀錄保留不刪
"""
import re

import db
from core import confirmations, intake, intake_rules
from core.tx import RuleViolation, StaleWrite

DATE = r"(\d{4})[/\-.年](\d{1,2})[/\-.月](\d{1,2})日?"
FIELDS = ("course", "teacher", "kind", "term_label", "non_course", "deadlines", "topic", "members")


def _date(m):
    y, mo, d = (int(x) for x in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}"


def extract(text):
    """從貼上的文字辨識專題資料。回傳 (fields, sources, unknown)。sources 記下每個欄位依據的原文片段。"""
    t = text or ""
    fields, sources = {}, {}

    def put(key, value, snippet):
        fields[key] = value
        sources[key] = snippet.strip()[:120]

    m = re.search(r"(?:課程(?:名稱)?|科目)\s*[：:]\s*([^\n，,。]{2,40})", t)
    if not m:
        m=re.search(r"(?:一門|修讀|選修|修了|這門)\s*[「『]?([^，,。！？\n」』]{1,40}?)[」』]?\s*(?:課程|這門課|課(?=要|需|的|，))",t)
    if m:
        put("course", m.group(1).strip(), m.group(0))
    m = re.search(r"(?:授課)?(?:老師|教師|教授)\s*[：:]\s*([^\n，,。（(]{2,20})", t)
    if m:
        put("teacher", m.group(1).strip(), m.group(0))
    m = re.search(r"(?:題目|主題)\s*[：:]\s*([^\n]{2,80})", t)
    if m and not re.search("未定|尚未|還沒|未決定|待定",m[1]):
        put("topic", m.group(1).strip(), m.group(0))
    m = re.search(r"(個人(?:作業|報告|專題)|分組|小組|組員)", t)
    if m:
        put("kind", "個人" if m.group(1).startswith("個人") else "小組", m.group(0))
    m = re.search(r"(?<!\d)(\d{3})\s*(?:學年度)?\s*(?:第\s*)?[-－]?\s*([12一二上下])\s*(?:學期)?", t)
    if m and ("學年" in t or "學期" in t or re.search(r"\d{3}-[12]", t)):
        sem = {"一": "1", "上": "1", "二": "2", "下": "2"}.get(m.group(2), m.group(2))
        put("term_label", f"{m.group(1)}-{sem}", m.group(0))
    m = re.search(r"(競賽|比賽|產學|實習|社團|研究計畫)", t)
    if m:
        put("non_course", True, m.group(0))
    deadlines, dsrc = {}, []
    for stage in ("期中", "期末"):
        for mm in re.finditer(stage + r"[^\n]{0,30}?" + DATE, t):
            deadlines[stage] = _date(re.search(DATE, mm.group(0)))
            dsrc.append(mm.group(0))
            break
    if not deadlines:
        unique=intake_rules.due(t,DATE)
        names=set(re.findall("期中|期末",t))
        if unique and len(names)<=1:
            deadlines[next(iter(names),"探索")]=unique
            dsrc.append(re.search(DATE,t)[0])
    if deadlines:
        put("deadlines", deadlines, "、".join(dsrc))
    m = re.search(r"組員\s*[：:]\s*([^\n]{2,200})", t)
    if m:
        names = [x.strip() for x in re.split(r"[、,，\s]+", m.group(1)) if 2 <= len(x.strip()) <= 6]
        if names:
            put("members", names, m.group(0))
    unknown = [k for k in ("course", "teacher", "kind", "term_label", "deadlines") if k not in fields]
    return fields, sources, unknown


def preview(text, overrides=None, attachment_ids=None, course_ids=None, by="組長", dry_run=False):
    """預覽：辨識、列出不確定的欄位、找出可能重複的既有專題，並建立待確認的 project.create。回傳預覽內容。"""
    overrides=dict(overrides or {})
    layout=overrides.pop("layout",None)
    if course_ids:
        if len(course_ids)!=1 or not isinstance(layout,dict):
            raise RuleViolation("請先從本人已授權的選課清單選取。")
        layout["moodle"]=course_ids[0]
    from core import uploads
    att = list(dict.fromkeys(int(a) for a in (attachment_ids or [])))
    rows = uploads.for_project(att, None, purposes=("專題預覽",)) if att else []
    from core import formal
    manual_sources=bool(layout is not None and rows and formal.enabled())
    for r in rows:
        if manual_sources and r["uploaded_by"]=="學習平台":
            from core import permissions
            permissions.require("real:Moodle")
            permissions.require("read:Moodle:intake_files")
        if r["project_id"] is not None:
            raise RuleViolation(f"附件「{r['original_name']}」已經用在別的專題。")
        if r["text_status"] != "已擷取":
            raise RuleViolation(f"附件「{r['original_name']}」讀不到文字：{r['text_note']}")
    text = (text or "").strip()
    if not text and not overrides and not rows and not layout:
        raise RuleViolation("請貼上課程或專題的說明文字、上傳附件，或直接填寫欄位。")
    fields, sources, unknown = extract(text) if text else ({}, {}, list(FIELDS))
    for r in rows:  # 貼上的文字優先，附件補上還沒辨識到的欄位，來源標出附件
        f2, s2, _ = extract(r["text"])
        for k, v in f2.items():
            if k not in fields and v not in (None, "", [], {}):
                fields[k] = v
                sources[k] = f"附件 {r['original_name']}：{s2.get(k, '')}"
    unknown = [k for k in unknown if k not in fields]
    for k, v in (overrides or {}).items():
        if k in FIELDS and v not in (None, ""):
            fields[k] = v
            sources[k] = "組長填寫"
    unknown = [k for k in unknown if k not in fields]
    fields.setdefault("kind", None)
    plan=None
    if layout is not None:
        plan=intake.prepare(layout,fields,text+"\n"+"\n".join(r["text"][:20000] for r in rows))
        if plan["extend"] and (att or fields.get("members")):
            raise RuleViolation("延續專題請先建立階段，再從專題內加入附件或變更成員。")
        if manual_sources:
            # Use the same transactional source storage as automatic personal intake.
            # Never leave a newly created project with a partially converted attachment list.
            from core.intake_revision import update_phases
            stages=plan["stages"]
            plan.setdefault("current_stage",stages[0]["name"])
            for st in stages:
                st.setdefault("outputs",[])
            brief_outputs=plan["brief"]["outputs"]
            update_phases(plan,text)
            plan["brief"]["outputs"]=brief_outputs
            active=next(st for st in stages if st["name"]==plan["current_stage"])
            for r in rows:
                hits=[st for st in stages if st["name"] in r["original_name"]]
                dest=hits[0] if len(hits)==1 else active
                docs=dest.setdefault("source_docs",[])
                if not any(d["id"]==r["id"] for d in docs):
                    docs.append(dict(id=r["id"],name=r["original_name"],sha=r["sha256"],
                                     source="學習平台" if r["uploaded_by"]=="學習平台" else "上傳"))
            att=[]
        if plan["extend"]:
            fields["kind"]=db.get_project(plan["extend"])["kind"]
        unknown=[k for k in unknown if not fields.get(k)]
    candidates = []
    if fields.get("course"):
        for p in db.query("SELECT id, course, topic, current_stage, term_label FROM projects WHERE course=?", (fields["course"],)):
            candidates.append({"project_id": p["id"], "course": p["course"], "topic": p["topic"], "stage": p["current_stage"],
                               "term_label": p["term_label"], "reason": "同名課程，可能是同一個專題的其他階段，請確認不要重複建立"})
    ready = all(fields.get(k) for k in ("course", "kind"))
    cid = None
    if ready and not dry_run:
        extend=plan and plan["extend"]
        title=plan["title"] if plan else fields["course"]
        impact=["延續專題 #"+str(extend) if extend else "新增專題"]
        if plan:
            impact.extend(r["name"]+" · "+("、".join(a["name"]+" 正式 "+(a["official"] or "未定")+" 內部 "+(a["internal"] or "未定") for a in r["areas"]) or "尚無繳交區") for r in plan["stages"])
            for r in plan["stages"]:
                if r.get("completed"): impact.append(r["name"]+" · 本人聲明已完成，保留歷史，不代表任務驗收。")
                if r.get("outputs"): impact.append(r["name"]+"繳交項目 · "+"、".join(r["outputs"]))
                if r.get('requirements'): impact.append(r['name']+' · 成果與規格要求 '+str(len(r['requirements']))+' 項')
                if r.get('source_docs'): impact.append(r['name']+' · 保留來源文件 '+str(len(r['source_docs']))+' 份')
            if plan.get("current_stage"): impact.append("目前階段 · "+plan["current_stage"])
            brief=plan["brief"]
            impact.append("課程 · "+fields["course"]+" · "+fields["kind"]+" · 題目"+(fields.get("topic") or "探索中"))
            if brief["team_size"]:
                impact.append(f"預計 {brief['team_size']} 人，未提供姓名不建立成員")
            if brief["requirement"]:
                impact.append("要求摘錄（待認定） · "+brief["requirement"])
            if brief["outputs"]:
                impact.append("繳交成果 · "+"、".join(brief["outputs"]))
        if candidates and not extend:
            impact.append("可能和既有專題重複")
        cid = confirmations.request("project.create", ("延續專題 · " if extend else "建立專題 · ")+title,
            {"scope":{"new_project":True},"fields":fields,"attachment_ids":att,"layout":plan},
            project_id=None,source_entry="任務頁",impact=impact)
    hint="建立獨立專題"
    if plan:
        names=" ".join(a["name"] for r in plan["stages"] for a in r["areas"])
        if re.search("隨堂|練習|小考|一般作業",names+" "+text):
            hint="可能是一般作業，可取消建立並改由時程追蹤"
        elif plan["extend"]:
            prior={r["stage"] for r in db.list_stages(plan["extend"])}
            hint="、".join(("補充繳交區" if r["name"] in prior else "新增階段")+" · "+r["name"] for r in plan["stages"])
        elif candidates:
            hint="有同課程專題，若延續相同研究請選取原專題，不同題目另建"
        elif len(plan["stages"])>1:
            hint="同一研究分階段進行，若題目不同請分開預覽"
    return {"preview_id": cid, "fields": fields, "sources": sources, "unknown": unknown, "candidates": candidates,
            "layout":plan,"recommendation":hint,"submission_areas":[a for r in plan["stages"] for a in r["areas"]] if plan else [], "ready": ready,
            "missing_required": [k for k in ("course", "kind") if not fields.get(k)],
            "note": "辨識只用程式規則，不會把文字送外部模型。不確定的欄位不會猜，請補上。"}


def _create_check(p):
    f = p["fields"]
    if p.get("layout"):
        intake.validate(p["layout"])
    if not f.get("course") or f.get("kind") not in ("個人", "小組"):
        raise RuleViolation("課程名稱與個人或小組是必填。")


def _create_exec(p, by):
    f = p["fields"]
    dl = f.get("deadlines") or {}
    stage = "期末" if dl.get("期末") and not dl.get("期中") else "期中"
    from core.tx import transaction
    with transaction() as c:  # 建立專題前確認自己還持有執行權（租約），超時後被對帳接手時不會重複建立
        confirmations.guard(c)
        plan=p.get("layout")
        if plan:
            stage=plan.get("current_stage") or plan["stages"][0]["name"]
        if plan and plan["extend"]:
            pid=plan["extend"]
            intake.save(c,pid,plan)
            if plan.get("current_stage"):
                c.execute("UPDATE projects SET current_stage=?,rev=rev+1 WHERE id=?",(plan["current_stage"],pid))
            return {"project_id":pid,"document_ids":[],"extended":True}
        pid = c.execute("INSERT INTO projects (course, topic, teacher, kind, ai_policy, current_stage, created_at, term_label, non_course)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", (f["course"], f.get("topic") or "", f.get("teacher") or "", f["kind"], "", stage,
                                                        db.now(), f.get("term_label"), int(bool(f.get("non_course"))))).lastrowid
        if plan:
            intake.save(c,pid,plan)
        else:
            for i, st in enumerate(db.STAGES,1):
                c.execute("INSERT INTO stages (project_id, stage, deadline, position) VALUES (?,?,?,?)", (pid,st,dl.get(st),i))
        from core import datasource
        datasource.mark_on_create(c, pid)
    (db.DATA_DIR / "projects" / str(pid)).mkdir(parents=True, exist_ok=True)
    db.log(pid, "組長", "建立專題", result=db.project_label({"course": f["course"], "topic": f.get("topic") or ""}))
    if f.get("members") and f["kind"] == "小組":
        db.replace_members(pid, [{"name": n, "role": "組員"} for n in f["members"]], by=by)
    docs = []
    if p.get("attachment_ids"):
        from core import uploads
        docs = [uploads.to_document(u, pid, stage, "作業要求", by=by) for u in p["attachment_ids"]]
    return {"project_id": pid, "document_ids": docs}


def set_flags(pid, by="組長", pinned=None, term_label=None, non_course=None):
    p = db.get_project(pid)
    if not p:
        return None
    fields = {}
    if pinned is not None:
        fields["pinned"] = int(bool(pinned))
    if non_course is not None:
        fields["non_course"] = int(bool(non_course))
    if term_label is not None:
        fields["term_label"] = term_label.strip() or None
    if fields:
        db.update_project(pid, **fields)
    return {"project_id": pid, **{k: (bool(v) if k in ("pinned", "non_course") else v) for k, v in fields.items()}}


def opened(pid):
    if not db.get_project(pid):
        return None
    db.execute("UPDATE projects SET last_accessed_at=? WHERE id=?", (db.now(), pid))
    return {"project_id": pid, "last_accessed": db.now()}


def members(pid):
    if not db.get_project(pid):
        return None
    rows = db.query("SELECT id, name, role, rev, removed_at FROM members WHERE project_id=? ORDER BY id", (pid,))
    return {"members": [dict(r) for r in rows if not r["removed_at"]],
            "removed": [dict(r) for r in rows if r["removed_at"]],
            "base": [{"id": r["id"], "rev": r["rev"]} for r in rows if not r["removed_at"]]}


def update_members(pid, rows, base, by="組長"):
    """修改成員（完整清單，沒列出的視為移出）。回傳新的版本快照與影響：被移出或改名的人還負責哪些任務。"""
    if not db.get_project(pid):
        raise RuleViolation("找不到這個專題。")
    if base is None:
        raise RuleViolation("修改成員要附上讀取時的版本（base）。")
    before = {m["id"]: m for m in db.list_members(pid)}
    clean = [{"id": r.get("id"), "name": r["name"].strip(), "role": r.get("role") or "組員",
              "consent": int(before[r["id"]]["consent"] or 0) if r.get("id") in before else 0} for r in rows if (r.get("name") or "").strip()]
    db.replace_members(pid, clean, by=by, base=base)
    after = {m["id"]: m for m in db.list_members(pid)}
    impact = []
    for mid, m in before.items():
        status = "移出" if mid not in after else ("改名" if after[mid]["name"] != m["name"] else None)
        if not status:
            continue
        tasks = db.query("SELECT t.id, t.code, t.name, t.stage FROM task_assignees a JOIN tasks t ON t.id=a.task_id"
                         " WHERE a.member_id=? AND a.removed_at IS NULL AND t.removed_at IS NULL", (mid,))
        impact.append({"member_id": mid, "name": m["name"], "change": status, "tasks": tasks,
                       "note": "負責紀錄保留，請重新分配這些任務" if status == "移出" else "任務表上的姓名文字請一併更新"})
    return {"base": members(pid)["base"], "impact": impact}


def _register():
    confirmations.register("project.create", label="建立專題", check=_create_check, execute=_create_exec,
                           done=lambda p, r: bool(db.get_meta("intake-created:"+p["layout"]["revision"])) if p.get("layout") else bool(db.query("SELECT 1 FROM projects WHERE course=? AND created_at >= ?",
                                                           (p["fields"]["course"], r["decided_at"]))),
                           idempotent=True,  # 建立前在同一個交易確認持有租約，對帳重做不會和原程序重複建立
                           alternatives=["修改辨識結果後重新預覽", "改用既有的專題（候選清單）"])


_register()
