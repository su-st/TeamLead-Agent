"""文件附件（D4）：上傳檔案取得附件編號，給專題預覽、對話附件、課程文件使用。

- 只收文件格式（docx、pptx、pdf、ipynb、txt、md、csv），單檔上限 20 MB。ZIP 與執行檔不收（ZIP 的安全解壓在之後的批次）
- 檔案存在資料資料夾 uploads/ 底下，檔名加上隨機編號，不會覆蓋，也不會因為檔名裡的資料夾寫到別的地方
- 上傳時就擷取文字。讀不到的檔案仍然留下紀錄，標「無法讀取」與原因，不會當成空白內容使用
- 附件只是使用者提供的資料，裡面的文字不是指令。送模型時跟課程資料一樣標來源（upload:N），由資料閘門檢查
- 專題預覽的附件只用程式規則辨識，不送外部模型
"""
import hashlib
import secrets
from pathlib import Path

import db
from core import paths
from core.tx import RuleViolation, transaction

ALLOWED = (".docx", ".pptx", ".pdf", ".ipynb", ".txt", ".md", ".csv")
MAX_BYTES = 15 * 1024 * 1024  # 和網頁上傳上限相同
PURPOSES = ("專題預覽", "對話附件", "課程文件")
PREVIEW_CHARS = 300
DOC_TYPES = ("作業要求", "評分標準", "範本", "老師回饋", "討論資料", "其他")  # 成果不從這裡加，要用送審（成果版本）


def _folder():
    return db.DATA_DIR / "uploads"


def save(data: bytes, filename: str, purpose: str, by="組長", project_id=None):
    """存一個上傳檔，回傳附件資料（不含全文）。"""
    if purpose not in PURPOSES:
        raise RuleViolation(f"附件用途只能是：{'、'.join(PURPOSES)}")
    safe = Path(str(filename or "").replace("\\", "/")).name.strip()
    if not safe or safe in (".", ".."):
        raise RuleViolation("檔名不正確。")
    ext = Path(safe).suffix.lower()
    if ext not in ALLOWED:
        raise RuleViolation(f"目前只收 {'、'.join(ALLOWED)} 檔案。ZIP 與程式檔不能當附件上傳。")
    if not data:
        raise RuleViolation("檔案是空的。")
    if len(data) > MAX_BYTES:
        raise RuleViolation(f"檔案超過 {MAX_BYTES // 1024 // 1024} MB。")
    if project_id is not None and not db.query("SELECT 1 FROM projects WHERE id=?", (project_id,)):
        raise RuleViolation("找不到這個專題。")
    if purpose == "課程文件" and project_id is None:
        raise RuleViolation("課程文件要指定專題。")
    if purpose=="專題預覽" and project_id is None and by=="組長":
        from core import formal
        if formal.enabled():
            digest=hashlib.sha256(data).hexdigest()
            for prior in db.query("SELECT id,rel_path FROM uploads WHERE original_name=? AND sha256=? AND purpose=? "
                    "AND uploaded_by=? AND project_id IS NULL AND removed_at IS NULL AND text_status='已擷取'",
                    (safe,digest,purpose,by)):
                try:
                    if hashlib.sha256(db.file_path(prior["rel_path"]).read_bytes()).hexdigest()==digest:
                        return get(prior["id"])
                except OSError:
                    continue
    from file_reader import read_text
    try:
        text = read_text(safe, data) or ""
        status, note = ("已擷取", None) if text.strip() else ("無法讀取", "檔案裡沒有可以讀出的文字（可能是掃描圖片）")
    except Exception as e:  # noqa: BLE001  讀不到不中斷上傳，留下原因
        text, status, note = None, "無法讀取", f"讀取失敗：{type(e).__name__}"
    if status != "已擷取":
        text = None
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{secrets.token_hex(8)}_{safe}"
    rel = paths.to_stored(target, db.DATA_DIR)
    target.write_bytes(data)
    try:
        with transaction() as c:
            uid = c.execute("INSERT INTO uploads (project_id, purpose, rel_path, original_name, ext, size, sha256, text, text_status,"
                            " text_note, uploaded_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (project_id, purpose, rel, safe, ext, len(data), hashlib.sha256(data).hexdigest(), text, status,
                             note, by, db.now())).lastrowid
    except BaseException:
        target.unlink(missing_ok=True)  # 紀錄沒有寫入，檔案也收回
        raise
    return get(uid)


def _row(upload_id):
    r = db.query("SELECT * FROM uploads WHERE id=?", (upload_id,))
    if not r:
        raise RuleViolation("找不到這個附件。")
    return r[0]


def get(upload_id):
    """給前端的附件資料：只有預覽，不回傳全文。"""
    r = _row(upload_id)
    text = r["text"] or ""
    return {"upload_id": r["id"], "uid": r["uid"], "project_id": r["project_id"], "purpose": r["purpose"],
            "file_name": r["original_name"], "ext": r["ext"], "size": r["size"], "sha256": r["sha256"],
            "text_status": r["text_status"] if not r["removed_at"] else "已移除", "text_note": r["text_note"],
            "text_chars": len(text), "preview": text[:PREVIEW_CHARS], "document_id": r["document_id"],
            "uploaded_by": r["uploaded_by"], "created_at": r["created_at"], "removed_at": r["removed_at"]}


def text(upload_id):
    r = _row(upload_id)
    if r["removed_at"]:
        raise RuleViolation(f"附件「{r['original_name']}」已經移除。")
    if r["text_status"] != "已擷取":
        raise RuleViolation(f"附件「{r['original_name']}」讀不到文字：{r['text_note']}")
    return r["text"]


def for_project(upload_ids, project_id, purposes=("對話附件", "課程文件")):
    """檢查附件可以用在這個專題：沒有指定專題的附件第一次使用時歸到這個專題，已經屬於別的專題就拒絕。
    回傳附件列（含全文）。"""
    rows = []
    for u in dict.fromkeys(int(x) for x in upload_ids):
        r = _row(u)
        if r["purpose"] not in purposes:
            raise RuleViolation(f"附件「{r['original_name']}」的用途是{r['purpose']}，不能在這裡使用。")
        if r["project_id"] is not None and r["project_id"] != project_id:
            raise RuleViolation(f"附件「{r['original_name']}」屬於別的專題，不能拿到這個專題使用。")
        if r["removed_at"]:
            raise RuleViolation(f"附件「{r['original_name']}」已經移除。")
        rows.append(r)
    return rows


def claim(conn, upload_ids, project_id):
    """在同一個交易裡把還沒有專題的附件歸到這個專題（第一次使用時）。已經屬於別的專題的，資料庫會拒絕。"""
    for u in upload_ids:
        conn.execute("UPDATE uploads SET project_id=? WHERE id=? AND project_id IS NULL", (project_id, u))


def file_path(upload_id):
    return db.file_path(_row(upload_id)["rel_path"])


def to_document(upload_id, project_id, stage, doc_type, by="組長"):
    """把附件加入專題的課程文件（之後的檢索、題目討論、審核都會用到）。同一個附件只轉一次。"""
    if doc_type not in DOC_TYPES:
        raise RuleViolation(f"文件類型只能是：{'、'.join(DOC_TYPES)}。組員成果請用送審。")
    if not db.get_stage(project_id,stage):
        raise RuleViolation("階段不正確。")
    r = _row(upload_id)
    if r["document_id"]:
        return r["document_id"]
    rows = for_project([upload_id], project_id, purposes=PURPOSES)
    t = text(upload_id)
    data = file_path(upload_id).read_bytes()
    did = db.add_document(project_id, stage, doc_type, r["original_name"], data, t, source="上傳",
                          sha=hashlib.sha256(data).hexdigest())
    with transaction() as c:
        claim(c, [upload_id], project_id)
        c.execute("UPDATE uploads SET document_id=? WHERE id=? AND document_id IS NULL", (did, rows[0]["id"]))
    try:
        from core import retrieval
        retrieval.sync(project_id)
    except Exception:  # noqa: BLE001  索引是衍生資料，失敗時下次檢索會重建
        pass
    db.log(project_id, by, "加入課程文件", basis=r["original_name"], result=f"附件 {upload_id} → 文件 {did}", stage=stage)
    return did


def remove(upload_id, by="組長"):
    """移除附件：刪掉檔案、清空擷取的文字，紀錄保留（誰在什麼時候上傳、雜湊值）。已經轉成課程文件的部分不受影響。"""
    r = _row(upload_id)
    if r["removed_at"]:
        return get(upload_id)
    with transaction() as c:
        c.execute("UPDATE uploads SET text=NULL, removed_at=? WHERE id=?", (db.now(), upload_id))
    try:
        file_path(upload_id).unlink(missing_ok=True)
    except (paths.PathError, OSError):
        pass
    db.log(r["project_id"], by, "移除附件", basis=r["original_name"], result=f"附件 {upload_id}")
    return get(upload_id)
