"""請求內容的嚴格驗證（不依賴網頁框架，Starlette 與 FastAPI 都用同一套）。

錯誤一律丟 InputError，由伺服器轉成 422 與中文說明。說明裡不會回傳使用者送來的內容。
這裡只檢查格式與範圍，業務規則（例如能不能更正、有沒有權限）仍由核心服務檢查。
"""
import re
import base64
import binascii

RESULTS = ("已達成", "未達成", "無法判定")
MAX_NAME = 120
MAX_TEXT = 200_000
MAX_NOTE = 2000
MAX_CORRECTIONS = 200


class InputError(ValueError):
    pass


def obj(body):
    if not isinstance(body, dict):
        raise InputError("請求內容必須是 JSON 物件。")
    return body


def ident(value, field, optional=False):
    """正整數編號。布林值、小數、字串數字以外的格式都拒絕。"""
    if value is None or value == "":
        if optional:
            return None
        raise InputError(f"缺少「{field}」。")
    if isinstance(value, bool):
        raise InputError(f"「{field}」格式不正確。")
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and value.isdigit() and len(value) <= 12:
        n = int(value)
    else:
        raise InputError(f"「{field}」格式不正確。")
    if n <= 0:
        raise InputError(f"「{field}」格式不正確。")
    return n


def text(value, field, max_len, optional=False):
    if value is None:
        if optional:
            return None
        raise InputError(f"缺少「{field}」。")
    if not isinstance(value, str):
        raise InputError(f"「{field}」必須是文字。")
    value = value.strip()
    if not value and not optional:
        raise InputError(f"請填寫「{field}」。")
    if len(value) > max_len:
        raise InputError(f"「{field}」太長，上限 {max_len} 字。")
    return value or None


def flag(value, field, default):
    if value is None:
        return default
    if not isinstance(value, bool):
        raise InputError(f"「{field}」必須是 true 或 false。")
    return value


def file_b64(value, max_bytes):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise InputError("檔案內容格式不正確。")
    if len(value) > max_bytes * 4 // 3 + 8:
        raise InputError(f"檔案太大，上限 {max_bytes // (1024 * 1024)} MB。")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise InputError("檔案內容不是正確的 base64 編碼。") from None
    if len(data) > max_bytes:
        raise InputError(f"檔案太大，上限 {max_bytes // (1024 * 1024)} MB。")
    return data


def filename(value):
    name = text(value, "檔名", MAX_NAME, optional=True)
    if name and any(c in name for c in '\\/:*?"<>|\x00'):
        raise InputError("檔名包含不允許的字元。")
    return name


def submit(body, max_bytes):
    body = obj(body)
    data = file_b64(body.get("file_b64"), max_bytes)
    out = {
        "name": text(body.get("name"), "成果名稱", MAX_NAME),
        "data": data,
        "filename": filename(body.get("filename")),
        "text": None if data else text(body.get("text"), "成果內容", MAX_TEXT, optional=True),
        "owner_member_id": ident(body.get("owner_member_id"), "負責成員", optional=True),
        "author_member_id": ident(body.get("author_member_id"), "作者", optional=True),
    }
    if data is not None and not out["filename"]:
        raise InputError("上傳檔案時要附上檔名。")
    if data is None and not out["text"]:
        raise InputError("請上傳檔案或貼上成果內容。")
    return out


def confirm(body):
    body = obj(body)
    raw = body.get("corrections") or []
    if not isinstance(raw, list) or len(raw) > MAX_CORRECTIONS:
        raise InputError("更正清單格式不正確。")
    fixes = []
    for i, c in enumerate(raw, 1):
        if not isinstance(c, dict):
            raise InputError(f"第 {i} 項更正格式不正確。")
        result = c.get("result")
        if result not in RESULTS:
            raise InputError(f"第 {i} 項更正的結果只能是：{'、'.join(RESULTS)}。")
        fixes.append({"result_id": ident(c.get("result_id"), f"第 {i} 項更正的判斷編號"),
                      "result": result,
                      "reason": text(c.get("reason"), f"第 {i} 項更正的理由", MAX_NOTE),
                      "basis_note": text(c.get("basis_note"), f"第 {i} 項更正的依據", MAX_NOTE, optional=True),
                      "review_item_id": ident(c.get("review_item_id"), f"第 {i} 項的審核項目", optional=True),
                      "suggestion": text(c.get("suggestion"), f"第 {i} 項的改善建議", MAX_NOTE, optional=True)})
    complete = flag(body.get("complete"), "完成", True)
    ret = body.get("return")
    if ret is not None:
        if complete or not isinstance(ret, dict):
            raise InputError("退回資料格式不正確。")
        ret = {"category": choice(ret.get("category"), "退回原因", RETURN_CATEGORIES),
               "note": text(ret.get("note"), "退回說明", MAX_NOTE, optional=True),
               "reply_due": day(ret.get("reply_due"), "回覆期限", optional=True)}
    return {"corrections": fixes, "complete": complete, "return_info": ret}


MARKS = ("採納", "拒絕", "調整後採用", "誤判", "未決")
RETURN_CATEGORIES = ("偏題", "缺漏", "其他")


def choice(value, field, options):
    if value not in options:
        raise InputError(f"「{field}」只能是：{'、'.join(options)}。")
    return value


def day(value, field, optional=False):
    import re
    if value in (None, "") and optional:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise InputError(f"「{field}」要是 YYYY-MM-DD 格式的日期。")
    return value


def mark(body):
    body = obj(body)
    return {"mark": choice(body.get("mark"), "標記", MARKS),
            "note": text(body.get("note"), "說明", MAX_NOTE, optional=True),
            "adjusted_text": text(body.get("adjusted_text"), "實際採用的內容", MAX_NOTE, optional=True)}


def missed(body):
    body = obj(body)
    correct = body.get("correct_to")
    return {"description": text(body.get("description"), "漏掉的問題", MAX_NOTE),
            "criterion_id": ident(body.get("criterion_id"), "驗收標準", optional=True),
            "evidence": text(body.get("evidence"), "依據", MAX_NOTE, optional=True),
            "correct_to": None if correct in (None, "") else choice(correct, "更正為", ("未達成", "無法判定"))}


def remap(body):
    body = obj(body)
    return {"task_id": ident(body.get("task_id"), "任務", optional=True)}


STAGES = ("期中", "期末")
ENTRIES = ("對話", "任務頁", "審核", "通知", "設定")


def stage(value):
    from core.intake import stage_name
    from core.tx import RuleViolation
    try:
        return stage_name(value)
    except RuleViolation as e:
        raise InputError(str(e)) from None


def message(body):
    body = obj(body)
    ctx = body.get("context")
    if ctx is not None and not isinstance(ctx, dict):
        raise InputError("進入點格式不正確。")
    ctx = {k: ident(ctx.get(k), k, optional=True) for k in ("task_id", "job_id", "document_id")} if ctx else None
    return {"text": text(body.get("text"), "訊息", 8000), "context": {k: v for k, v in ctx.items() if v} if ctx else None}


def conversation(body):
    body = obj(body)
    return {"project_id": ident(body.get("project_id"), "專題", optional=True), "title": text(body.get("title"), "標題", 80, optional=True)}


def decide(body):
    body = obj(body)
    approve = body.get("approve")
    if not isinstance(approve, bool):
        raise InputError("「approve」必須是 true 或 false。")
    rev = body.get("rev")
    if rev is not None and (isinstance(rev, bool) or not isinstance(rev, int) or rev < 0):
        raise InputError("「rev」格式不正確。")
    ret = body.get("return")
    if ret is not None:
        if approve or not isinstance(ret, dict):
            raise InputError("「return」只能和 approve:false 一起使用。")
        ret = {"category": choice(ret.get("category"), "退回原因", RETURN_CATEGORIES),
               "note": text(ret.get("note"), "退回說明", MAX_NOTE, optional=True),
               "reply_due": day(ret.get("reply_due"), "回覆期限", optional=True)}
    return {"approve": approve, "reason": text(body.get("reason"), "理由", MAX_NOTE, optional=True),
            "via": choice(body.get("via") or "任務頁", "確認的來源", ENTRIES), "rev": rev,
            "extra": {"return": ret} if ret else None}


def stage_feedback(body):
    body = obj(body)
    return {"stage": stage(body.get("stage")), "feedback": text(body.get("feedback"), "意見", MAX_NOTE, optional=True) or ""}


def stage_only(body):
    body = obj(body)
    return {"stage": stage(body.get("stage"))}


def topic(body):
    body = obj(body)
    return {"stage": stage(body.get("stage")), "topic": text(body.get("topic"), "題目", 200),
            "note": text(body.get("note"), "題目說明", MAX_NOTE, optional=True) or ""}


def base(value):
    if not isinstance(value, list) or len(value) > 500:
        raise InputError("缺少讀取時的版本（base），請重新載入後再改。")
    out = []
    for i, b in enumerate(value, 1):
        if not isinstance(b, dict):
            raise InputError("版本格式不正確。")
        rev = b.get("rev")
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
            raise InputError("版本格式不正確。")
        out.append({"id": ident(b.get("id"), f"第 {i} 筆版本的編號"), "rev": rev})
    return out


def goals(body):
    body = obj(body)
    raw = body.get("goals")
    if not isinstance(raw, list) or not raw or len(raw) > 100:
        raise InputError("目標清單格式不正確。")
    rows = []
    for i, g in enumerate(raw, 1):
        if not isinstance(g, dict):
            raise InputError(f"第 {i} 項目標格式不正確。")
        rows.append({"id": ident(g.get("id"), f"第 {i} 項目標的編號", optional=True),
                     "item": text(g.get("item"), f"第 {i} 項目標", 300),
                     "criteria": text(g.get("criteria"), f"第 {i} 項的驗收標準", MAX_NOTE, optional=True) or "",
                     "source": text(g.get("source"), f"第 {i} 項的來源", 40, optional=True) or "組長新增",
                     "basis": text(g.get("basis"), f"第 {i} 項的依據", MAX_NOTE, optional=True) or ""})
    return {"stage": stage(body.get("stage")), "goals": rows, "base": base(body.get("base"))}


TASK_TEXT = {"code": 20, "name": 200, "task_type": 40, "line": 80, "phase": 80, "goal_refs": 200, "description": MAX_NOTE,
             "criteria": MAX_NOTE, "deliverable": 300, "assignee": 200, "due_date": 10, "workload_basis": 500}


def tasks(body):
    body = obj(body)
    raw = body.get("tasks")
    if not isinstance(raw, list) or len(raw) > 200:
        raise InputError("任務清單格式不正確。")
    rows = []
    for i, t in enumerate(raw, 1):
        if not isinstance(t, dict):
            raise InputError(f"第 {i} 個任務格式不正確。")
        if not isinstance(t.get("name"), str) or not t["name"].strip():
            raise InputError(f"第 {i} 個任務缺少名稱（清單裡不見的任務會被移除，所以每個任務都要完整送出）。")
        row = {"id": ident(t.get("id"), f"第 {i} 個任務的編號", optional=True)}
        for k, n in TASK_TEXT.items():
            if k in t:
                row[k] = text(t.get(k), f"第 {i} 個任務的 {k}", n, optional=k != "name") or ("" if k != "name" else None)
        if row.get("due_date"):
            day(row["due_date"], f"第 {i} 個任務的截止日")
        if "workload" in t:
            if t["workload"] not in (1, 2, 3):
                raise InputError(f"第 {i} 個任務的工作量只能是 1、2、3。")
            row["workload"] = t["workload"]
        rows.append(row)
    return {"stage": stage(body.get("stage")), "tasks": rows, "base": base(body.get("base"))}


def tier(body):
    body = obj(body)
    return {"tier": choice(body.get("tier"), "服務方案", ("免費", "付費")), "note": text(body.get("note"), "說明", MAX_NOTE, optional=True) or ""}


def consent(body):
    body = obj(body)
    return {"decision": choice(body.get("decision"), "決定", ("同意", "撤回", "拒絕")),
            "method": text(body.get("method"), "取得方式", 80)}


def permission(body):
    body = obj(body)
    return {"scope": text(body.get("scope"), "授權範圍", 60), "resource": text(body.get("resource"), "對象", 80, optional=True) or "*",
            "note": text(body.get("note"), "說明", MAX_NOTE, optional=True)}


def event_resolve(body):
    body = obj(body)
    return {"status": choice(body.get("status") or "已處理", "處理結果", ("已處理", "已忽略"))}


def empty(body):
    obj(body)
    return {}


def cursor(value):
    import re
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"o:\d{1,6}", value):
        raise InputError("分頁游標格式不正確，請使用上一頁回傳的 next_cursor。")
    return value


def project_preview(body):
    body = obj(body)
    ov = body.get("overrides") or {}
    if not isinstance(ov, dict):
        raise InputError("欄位格式不正確。")
    clean = {}
    if "layout" in ov:
        clean["layout"]=obj(ov["layout"])
    for k in ("course", "teacher", "topic", "term_label"):
        if k in ov:
            clean[k] = text(ov[k], k, 120, optional=True)
    if "kind" in ov:
        clean["kind"] = choice(ov["kind"], "個人或小組", ("個人", "小組"))
    if "non_course" in ov:
        clean["non_course"] = flag(ov["non_course"], "非課程專題", False)
    if "deadlines" in ov:
        if not isinstance(ov["deadlines"], dict):
            raise InputError("截止日格式不正確。")
        clean["deadlines"] = {stage(k): day(v, f"{k}截止日") for k, v in ov["deadlines"].items()}
    ids = []
    for key in ("attachment_ids", "course_ids"):
        v = body.get(key) or []
        if not isinstance(v, list):
            raise InputError(f"「{key}」格式不正確。")
        ids.append([ident(x, key) for x in v])
    return {"text": text(body.get("text"), "說明文字", 20000, optional=True) or "", "overrides": clean,
            "attachment_ids": ids[0], "course_ids": ids[1],"dry_run":flag(body.get("dry_run"),"僅預覽",False)}


def project_create(body):
    body = obj(body)
    rev = body.get("rev")
    if rev is not None and (isinstance(rev, bool) or not isinstance(rev, int) or rev < 0):
        raise InputError("「rev」格式不正確。")
    return {"preview_id": ident(body.get("preview_id"), "預覽編號"), "rev": rev}


def project_flags(body):
    body = obj(body)
    return {"pinned": flag(body.get("pinned"), "釘選", None), "non_course": flag(body.get("non_course"), "非課程專題", None),
            "term_label": text(body.get("term_label"), "學期", 20, optional=True) if "term_label" in body else None}


def members(body):
    body = obj(body)
    raw = body.get("members")
    if not isinstance(raw, list) or len(raw) > 30:
        raise InputError("成員清單格式不正確。")
    rows = []
    for i, m in enumerate(raw, 1):
        if not isinstance(m, dict):
            raise InputError(f"第 {i} 位成員格式不正確。")
        rows.append({"id": ident(m.get("id"), f"第 {i} 位成員的編號", optional=True), "name": text(m.get("name"), f"第 {i} 位成員的姓名", 40),
                     "role": choice(m.get("role") or "組員", f"第 {i} 位成員的角色", ("組長", "組員"))})
    return {"members": rows, "base": base(body.get("base"))}


def mark_read(body):
    body = obj(body)
    ids = body.get("event_ids") or []
    if not isinstance(ids, list) or len(ids) > 500:
        raise InputError("事件清單格式不正確。")
    return {"event_ids": [ident(x, "事件編號") for x in ids], "all_events": flag(body.get("all"), "全部", False)}


# ---------- D4：附件、修改副本、版本、核驗、潤飾、規則版本、凍結 ----------
UPLOAD_PURPOSES = ("專題預覽", "對話附件", "課程文件")
DOC_TYPES = ("作業要求", "評分標準", "範本", "老師回饋", "討論資料", "其他")
MAX_EDITS = 50


def timestamp(value, field):
    """斷線重連用的時間（伺服器回傳的 updated_at 原樣送回）。"""
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value):
        raise InputError(f"「{field}」格式不正確，請送回伺服器給的 updated_at。")
    return value


def ids(value, field, max_n=20):
    v = value or []
    if not isinstance(v, list) or len(v) > max_n:
        raise InputError(f"「{field}」格式不正確（最多 {max_n} 個）。")
    return [ident(x, field) for x in v]


def shared_word(body):
    body=obj(body)
    op=choice(body.get("op"),"操作",("propose","map","stop","test"))
    args=dict(stage=text(body.get("stage"),"階段",40),op=op,
              rev=ident(body.get("rev"),"來源版本",optional=op=="propose"))
    if op=="propose":
        args["path"]=text(body.get("path"),"單檔位置",500)
    elif op=="map":
        if not isinstance(body.get("ids"),list):
            raise InputError("請指定任務清單。")
        args.update(key=text(body.get("key"),"章節",64),ids=ids(body["ids"],"任務",100))
    return args


def tracking(body):
    body=obj(body)
    stage=text(body.get("stage"),"階段",40)
    stop=ident(body.get("stop"),"追蹤紀錄",optional=True)
    if stop:
        return dict(stage=stage,stop=stop)
    change=ident(body.get("change"),"追蹤紀錄",optional=True)
    if change:
        return dict(stage=stage,change=change,task_ids=ids(body.get("task_ids"),"對應任務",100))
    name=filename(body.get("filename"))
    if not name or body.get("allow") is not True:
        raise InputError("請選檔並授權本站分析。")
    modified=body.get("modified")
    if modified is not None and (type(modified) is not int or not 0<modified<253402300799000):
        raise InputError("修改時間無效。")
    return dict(stage=stage,filename=name,folder=filename(body.get("folder")) or "",
                data=file_b64(body.get("file_b64"),15*1024*1024),modified=modified,
                task_ids=ids(body.get("task_ids"),"對應任務",100))


def upload(body, max_bytes):
    body = obj(body)
    data = file_b64(body.get("file_b64"), max_bytes)
    if data is None:
        raise InputError("請附上檔案（file_b64）。")
    name = filename(body.get("filename"))
    if not name:
        raise InputError("上傳檔案時要附上檔名。")
    return {"data": data, "filename": name, "purpose": choice(body.get("purpose"), "用途", UPLOAD_PURPOSES),
            "project_id": ident(body.get("project_id"), "專題", optional=True)}


def add_document(body):
    body = obj(body)
    return {"upload_id": ident(body.get("upload_id"), "附件"), "stage": stage(body.get("stage")),
            "doc_type": choice(body.get("doc_type"), "文件類型", DOC_TYPES)}


def message_d4(body):
    out = message(body)
    out["attachment_ids"] = ids(obj(body).get("attachment_ids"), "附件", 5)
    return out


def revise(body):
    body = obj(body)
    raw = body.get("edits")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_EDITS:
        raise InputError(f"修改清單要有 1 到 {MAX_EDITS} 項。")
    edits = []
    for i, e in enumerate(raw, 1):
        if not isinstance(e, dict):
            raise InputError(f"第 {i} 項修改格式不正確。")
        edits.append({"方式": choice(e.get("method"), f"第 {i} 項的方式", ("取代", "新增")),
                      "原文": text(e.get("original"), f"第 {i} 項的原文", 2000),
                      "修改後": text(e.get("revised"), f"第 {i} 項的修改後", 4000, optional=True) or "",
                      "依據": text(e.get("basis"), f"第 {i} 項的依據", 500, optional=True) or "",
                      "review_item_id": ident(e.get("review_item_id"), "審核項目", optional=True),
                      "style_suggestion_id": ident(e.get("style_suggestion_id"), "風格建議", optional=True)})
    return {"edits": edits, "review_id": ident(body.get("review_id"), "審核", optional=True)}


def checks(body):
    body = obj(body)
    return {"compare_with": ident(body.get("compare_with"), "對照版本", optional=True)}


def polish(body):
    body = obj(body)
    return {"note": text(body.get("note"), "說明", 500, optional=True) or ""}


def polish_apply(body):
    body = obj(body)
    seqs = body.get("seqs")
    if not isinstance(seqs, list) or not seqs or len(seqs) > 20:
        raise InputError("請選 1 到 20 項建議（seqs）。")
    return {"seqs": [ident(s, "建議序號") for s in seqs]}


def rule_scope(body):
    b=obj(body)
    ids=b.get("projects",[])
    if not isinstance(ids,list) or len(ids)>50:
        raise InputError("請指定至多 50 個專題。")
    return dict(projects=[ident(i,"專題") for i in ids],version_no=ident(b.get("version_no"),"版本"),
                term=text(b.get("term"),"學期",60),start=day(b.get("start"),"開始日"),end=day(b.get("end"),"截止日"),
                form=choice(b.get("form"),"形式",("全部","書面報告","程式","簡報")),reason=text(b.get("reason"),"適用依據",500))


def rule_rollback(body):
    body = obj(body)
    return {"version_no": ident(body.get("version_no"), "規則版本")}


def page_limit(raw, default, maximum):
    """每頁筆數：沒有給用預設值，超過上限或小於 1 回 422（不默默改成別的數字）。"""
    if raw in (None, ""):
        return default
    n = ident(raw, "每頁筆數")
    if n > maximum:
        raise InputError(f"每頁筆數最多 {maximum}。")
    return n


# ---------- D4 下半 ----------
def carry(body):
    body = obj(body)
    return {"from_stage": stage(body.get("from_stage")), "to_stage": stage(body.get("to_stage")),
            "goal_ids": ids(body.get("goal_ids"), "目標", 100), "task_ids": ids(body.get("task_ids"), "任務", 200),
            "goals_base": base(body.get("goals_base")) if body.get("goals_base") is not None else None,
            "tasks_base": base(body.get("tasks_base")) if body.get("tasks_base") is not None else None,
            "note": text(body.get("note"), "說明", 300, optional=True) or ""}


def lottery(body):
    body = obj(body)
    return {"stage": stage(body.get("stage")), "task_ids": ids(body.get("task_ids"), "任務", 200) or None,
            "member_ids": ids(body.get("member_ids"), "成員", 50) or None,
            "seed": text(body.get("seed"), "亂數種子", 64, optional=True)}


def export(body):
    body = obj(body)
    t = body.get("target_ids") or {}
    if not isinstance(t, dict):
        raise InputError("「target_ids」格式不正確。")
    clean = {}
    if t.get("package_id") is not None:
        clean["package_id"] = ident(t.get("package_id"), "任務包")
    if body.get("scope") == "任務包" and "package_format" in t:
        clean["package_format"] = choice(t["package_format"], "任務包檔案格式", ("md", "docx", "both"))
    if t.get("member_ids"):
        clean["member_ids"] = ids(t.get("member_ids"), "成員", 50)
    if t.get("version_ids"):
        clean["version_ids"] = ids(t.get("version_ids"), "成果版本", 50)
    return {"scope": choice(body.get("scope"), "匯出範圍", ("任務包", "專題摘要", "成果版本")),
            "fmt": choice(body.get("format"), "格式", ("docx", "zip")),
            "stage": stage(body.get("stage")) if body.get("stage") else None, "target_ids": clean,
            "mode": choice(body.get("mode") or "全部", "匯出方式", ("全部", "變更")),
            "since_rev": ident(body.get("since_rev"), "比較的版本", optional=True)}


def retention(body):
    body = obj(body)
    return {"mode": choice(body.get("mode"), "處理方式", ("去識別", "刪除附件與檔案")),
            "include_leader": flag(body.get("include_leader"), "包含組長", False)}


# ---------- D5 ----------
def memory_add(body):
    body = obj(body)
    return {"content": text(body.get("content"), "記憶內容", 500), "kind": choice(body.get("kind") or "脈絡", "種類", ("偏好", "脈絡", "事實")),
            "project_id": ident(body.get("project_id"), "專題", optional=True)}


def memory_update(body):
    body = obj(body)
    if not isinstance(body.get("rev"), int) or isinstance(body.get("rev"), bool):
        raise InputError("缺少讀取時的版本（rev）。")
    return {"content": text(body.get("content"), "記憶內容", 500), "rev": body["rev"]}


def memory_status(body):
    body = obj(body)
    return {"active": flag(body.get("active"), "有效", None) if body.get("active") is not None else _missing("active")}


def _missing(f):
    raise InputError(f"缺少「{f}」。")


def preference(body):
    body = obj(body)
    if "value" not in body:
        raise InputError("缺少「value」。")
    rev = body.get("rev")
    if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool)):
        raise InputError("「rev」格式不正確。")
    return {"key": text(body.get("key"), "設定", 60), "value": body["value"], "rev": rev}


def project_link(body):
    body = obj(body)
    st = body.get("stage")
    return {"platform": choice(body.get("platform"), "平台", ("GitHub", "OneDrive", "Moodle")),
            "target": text(body.get("target"), "範圍", 400), "stage": stage(st) if st else None}


def data_source(body):
    body = obj(body)
    rev = body.get("rev")
    if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool)):
        raise InputError("「rev」格式不正確。")
    return {"data_type": choice(body.get("data_type"), "資料來源", ("真實", "歷史", "控制", "模擬", "未知")),
            "reason": text(body.get("reason"), "原因", 300, optional=True) or "", "rev": rev}


def skill_propose(body):
    body = obj(body)
    return {"content": text(body.get("content"), "Skill 內容", 20000)}


def integration_credential(body):
    body = obj(body)
    return {"configured": flag(body.get("configured"), "已設定", None) if body.get("configured") is not None else _missing("configured"),
            "hint": text(body.get("hint"), "設定位置說明", 80, optional=True)}


def integration_authorize(body):
    body = obj(body)
    scopes = body.get("scopes")
    if not isinstance(scopes, list) or not scopes or len(scopes) > 10:
        raise InputError("請選擇要授權的範圍（scopes）。")
    return {"scopes": [text(s, "範圍", 40) for s in scopes]}


def rule_suggest(body):
    body = obj(body)
    return {"content": text(body.get("content"), "規則內容", 300), "form": choice(body.get("form") or "全部", "形式", ("全部", "書面報告", "簡報", "程式")),
            "reason": text(body.get("reason"), "理由", 300, optional=True) or ""}


def clash_apply(body):
    body = obj(body)
    return {"clash_id": ident(body.get("clash_id"), "撞期建議")}


# ---------- D5 第二批 ----------
def skill_variant(body):
    body = obj(body)
    scope = body.get("scope") or {}
    if not isinstance(scope, dict):
        raise InputError("「scope」格式不正確。")
    lst = lambda k: [text(x, k, 60) for x in (scope.get(k) or [])][:20]  # noqa: E731
    return {"slug": text(body.get("slug"), "代號", 40), "name": text(body.get("name"), "名稱", 60),
            "scope": {"courses": lst("courses"), "forms": lst("forms")}, "content": text(body.get("content"), "Skill 內容", 20000)}


def pr_plan(body):
    body = obj(body)
    pulls = body.get("pulls")
    if not isinstance(pulls, list) or not pulls or len(pulls) > 100:
        raise InputError("請附上 1 到 100 筆 PR（pulls）。")
    out = []
    for p in pulls:
        if not isinstance(p, dict):
            raise InputError("PR 格式不正確。")
        out.append({"number": ident(p.get("number"), "PR 編號"), "title": text(p.get("title"), "標題", 300, optional=True) or "",
                    "branch": text(p.get("branch"), "分支", 200, optional=True) or "",
                    "labels": [text(x, "標籤", 60) for x in (p.get("labels") or [])][:20], "author": text(p.get("author"), "帳號", 60, optional=True)})
    return {"stage": stage(body.get("stage")), "pulls": out}


def _budget(body, fields):
    b=obj(body)
    if set(b)!={"rev",*fields} or type(b["rev"]) is not int or not 0<=b["rev"]<2**31:
        raise InputError("模型額度欄位或版本不正確。")
    return b


def budget_plan(body):
    extras=("review_model","review_calls") if "review_model" in obj(body) else ()
    extra_advice=("local_advice",) if "local_advice" in body else ()
    b=_budget(body,("mode","model","calls","minutes","limit","ceiling")+extras+extra_advice)
    if extra_advice and type(b["local_advice"]) is not bool:
        raise InputError("本機自主建議須明確勾選。")
    if extras:
        b=dict(b,review_model=text(b["review_model"],"審核模型",80))
    return dict(b,model=text(b["model"],"模型",80),
                mode=choice(b["mode"],"模式",("隔離演練","免費單次","免費專題")))


def budget_revoke(body):
    b=_budget(body,("review_only",) if "review_only" in obj(body) else ())
    if type(b.get("review_only",False)) is not bool:
        raise InputError("撤銷範圍不正確。")
    return b


def budget_simulate(body):
    b=_budget(body,("request_id","actual","model") if "model" in obj(body) else ("request_id","actual"))
    if "model" in b:
        b=dict(b,model=text(b["model"],"演練模型",80))
    if not isinstance(b["request_id"],str) or not re.fullmatch(r"[a-f0-9]{32}",b["request_id"]):
        raise InputError("請求編號不正確。")
    n=b["actual"]
    if n is not None and (type(n) is not int or not 0<=n<=10**9):
        raise InputError("結算金額不正確。")
    return b


def change_request(body, confirm=False):
    b=obj(body)
    if set(b)!=({"old","new","token","judgments"} if confirm else {"old","new"}):
        raise InputError("要求版本欄位不符。")
    result={key:ident(b[key],key) for key in ("old","new")}
    if confirm:
        choices=obj(b["judgments"])
        if (not isinstance(b["token"],str) or not re.fullmatch("[0-9a-f]{64}",b["token"])
                or not 1<=len(choices)<=100 or not all(re.fullmatch(r"(目標|任務)[1-9][0-9]{0,17}",k)
                and v in ("需調整","不影響","待釐清") for k,v in choices.items())):
            raise InputError("版本指紋或影響判斷不正確。")
        result.update(token=b["token"],judgments=choices)
    return result


def specialist(body):
    if set(obj(body)) - {"stage","kind","target"}:
        raise InputError("委派欄位不符。")
    return dict(stage=stage(body.get("stage")), kind=text(body.get("kind"),"能力",32),
                target=ident(body.get("target"),"編號",optional=True))


def arbitration(body):
    if set(obj(body)) != {"jid","choice","reason"}:
        raise InputError("請提供工作、意見及理由。")
    return dict(jid=ident(body["jid"],"工作"),choice=text(body["choice"],"意見",8),
                reason=text(body["reason"],"理由",500))


def observations(body):
    if set(obj(body))!={"stage","rev","source_rev","records"}:
        raise InputError("延伸紀錄欄位不符。")
    return dict(body,stage=stage(body["stage"]))


def learning_choice(body):
    if set(obj(body))!={"jid","index"} or type(body["index"]) is not int or not 0<=body["index"]<40:
        raise InputError("請指定工作與有效候選。")
    return dict(jid=ident(body["jid"],"工作"),index=body["index"])


def cancel_group(body):
    if set(obj(body))!={"reply"}:
        raise InputError("只接受回覆編號。")
    return {"reply":ident(body["reply"],"回覆")}


def discussion_selection(body):
    if set(obj(body))!={"jid","token","anchor","indices"} or not isinstance(body["indices"],list):
        raise InputError("請指定討論工作、版本、關聯與段落。")
    return dict(jid=ident(body["jid"],"工作"),token=text(body["token"],"版本",64),
                anchor=None if body["anchor"] is None else text(body["anchor"],"關聯",32),
                indices=body["indices"])

def course_lookup(body):
    body=dict(obj(body))
    extra={}
    if "owner" in body:
        extra["owner"]=_owner(body.pop("owner"))
    if "news" in body:
        if body.pop("news") is not True or "course" not in body or "assignment" in body or not extra:
            raise InputError("請選取公告來源。")
        extra["news"]=True
    if set(obj(body))-{"course","assignment"} or ("assignment" in body and "course" not in body):
        raise InputError("請使用本人已選取的課程及作業編號。")
    return {**extra,**{k:ident(v,k) for k,v in body.items()}}

def station(body):
    b=obj(body)
    action=choice(b.get("action"),"測試操作",("single","connect","select","sync","revoke","probe"))
    expected={"action"}
    if action=="select":
        expected.update(("name","digest"))
        if any(type(b.get(k))!=str or not 1<=len(b[k])<=120 for k in ("name","digest")):
            raise InputError("請選取同步清單內的型號。")
    if action=="probe":
        expected.update(("pid","budget"))
        if b.get("use_saved") is True and "key" not in b:
            expected.add("use_saved")
        if "key" in b:
            expected.add("key")
            if not isinstance(b["key"],str) or not re.fullmatch("[A-Za-z0-9_-]{16,160}",b["key"]):
                raise InputError("請核對金鑰格式。")
        if type(b.get("pid"))!=int or not re.fullmatch("[a-f0-9]{32}",str(b.get("budget"))):
            raise InputError("請核對專題與單次核准。")
    if set(b)!=expected:
        raise InputError("測試操作欄位不符。")
    return b

def public_doi(body):
    if set(obj(body))!={"doi"}:
        raise InputError("僅限單一公開 DOI。")
    return {"doi":text(body["doi"],"公開 DOI",160)}

def draft_analysis(body):
    if set(obj(body)) not in ({"text"},{"text","ticket"}):
        raise InputError("只接受建案文字及本次授權。")
    if "ticket" in body and (not isinstance(body["ticket"],str) or not re.fullmatch("[a-f0-9]{32}",body["ticket"])):
        raise InputError("請重新核對授權。")
    return dict(text=text(body["text"],"合成專題需求",3000),ticket=body.get("ticket"))


def resource_policy(body):
    return {"change":obj(body)}

def _owner(value):
    if not isinstance(value,str) or not re.fullmatch("[a-f0-9]{64}",value):
        raise InputError("請重新登入。")
    return value


def school(body):
    b=obj(body)
    op=b.get("action")
    if op in ("forget","disconnect","resume") and set(b)=={"action"}:
        return b
    if op=="resume" and set(b)=={"action","owner"}:
        return dict(action=op,owner=_owner(b["owner"]))
    if b.get("policy") is True:
        if op=="saved" and set(b)=={"action","policy"}:
            return b
        if (op=="login" and set(b)=={"action","policy","username","password","save","auto"}
                and all(type(b[k]) is bool for k in ("save","auto")) and (not b["auto"] or b["save"])
                and all(isinstance(b[k],str) and 0<len(b[k])<=256 and b[k].strip() for k in ("username","password"))):
            return b
    raise InputError("請核對本人帳密、校方許可及授權選項。")

def catalog(body):
    b=obj(body)
    if b.get("service") in ("Gemini","Claude","OpenAI"):
        if b.get("action") in ("status","forget","refresh","import") and set(b)=={"service","action"}:
            return b
        if (b.get("action")=="verify" and set(b)=={"service","action","key","save"}
                and type(b["save"]) is bool and isinstance(b["key"],str)
                and re.fullmatch("[A-Za-z0-9._-]{16,512}",b["key"])):
            return b
    raise InputError("請核對服務、金鑰及保存方式。")


def formal_models(body):
    b=obj(body)
    if b.get("action") in ("list","status") and set(b)=={"action"}: return b
    if b.get("action") in ("local","cloud") and set(b)=={"action","models","daily","consent"} and b["consent"] is True and isinstance(b["models"],list) and len(b["models"])<=20 and all(isinstance(x,str) and re.fullmatch(r"[A-Za-z0-9_./:-]{1,180}",x) for x in b["models"]):
        return {k:v for k,v in b.items() if k!="consent"}
    raise InputError("請核對模型及本人授權。")


def personal_intake(body):
    b=obj(body)
    if set(b)=={"saved"} and b["saved"] is True:
        return dict(saved=True)
    if set(b)=={"previous","correction"}:
        return dict(previous=project_preview(b["previous"]),correction=text(b["correction"],"補充",1500))
    allowed={"text","attachment_ids","course_id","project_id","standalone","kind","manual_course","assignment_ids","download_consent","offline","rules_only"}
    if set(b)-allowed: raise InputError("建案欄位不符。")
    result=dict(text=text(b.get("text"),"專題需求",3000,optional=True) or "",
                course_id=ident(b.get("course_id"),"課程",optional=True),project_id=ident(b.get("project_id"),"專題",optional=True),
                standalone=flag(b.get("standalone"),"非課程專題",False),
                manual_course=text(b.get("manual_course"),"課程名稱",120,optional=True))
    if "rules_only" in b: result["rules_only"]=flag(b["rules_only"],"僅使用規則",False)
    if "offline" in b: result["offline"]=flag(b["offline"],"本機建案",False)
    if "download_consent" in b: result["download_consent"]=flag(b["download_consent"],"附件讀取授權",False)
    if b.get("kind"): result["kind"]=choice(b["kind"],"專題類型",("個人","小組"))
    for k in ("attachment_ids","assignment_ids"):
        if k in b:
            raw=b[k]
            if not isinstance(raw,list) or len(raw)>30: raise InputError("選取項目過多。")
            result[k]=[ident(x,k) for x in raw]
    return result
