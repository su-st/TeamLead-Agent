"""資料來源追蹤：模型呼叫用到哪些原始資料，不只靠文字比對判斷。

三層，任何一層找到的來源都要通過授權檢查：
1. 宣告：呼叫端明確列出用到的資料，例如 document:3、version:12、section:40、call:7。
   新核心的流程一律要宣告，沒有宣告就拒絕
2. 流程範圍：在同一個 flow() 裡，前一次模型輸出（例如摘要）會自動加入後面呼叫的來源。
   程式把摘要拆開、改寫、只取一部分再送出，來源也不會消失
3. 內容比對（第二道檢查）：用 16 字的重疊片段比對全部專題的文件、成果、成果版本，
   以及過去模型輸出的雜湊指紋。比對到的來源如果不在宣告與流程範圍裡，直接拒絕

call:N 會展開成那次呼叫當時的原始來源，所以摘要的摘要也追得回去。
資料只能用在所屬的專題，跨專題需要針對兩個專題的明確授權。
限制：人自己讀完再用自己的話重寫，程式無法知道來源，這種內容視為使用者自己輸入的文字。
"""
import contextlib
import hashlib
import json
import re
import threading

import db

WINDOW = 16        # 比對片段的字數（去掉空白後）
STRIDE = 4         # 來源每隔幾個字取一個片段
MAX_SOURCE = 60000  # 每份來源最多比對的字數
KINDS = ("document", "submission", "version", "section", "call", "upload")
REF = re.compile(r"^(document|submission|version|section|call|upload):(\d+)$")

_local = threading.local()


class SourceError(Exception):
    """宣告的來源格式不對或不存在。"""


# ---------- 片段與指紋 ----------
@contextlib.contextmanager
def intake_uploads(ids):
    from core import formal, uploads
    formal.require()
    rows=uploads.for_project(ids,None,purposes=('專題預覽',))
    if any(r['project_id'] is not None or r['text_status']!='已擷取' for r in rows):
        raise SourceError('建案附件範圍無效。')
    previous=getattr(_local,'intake_ids',set())
    _local.intake_ids={r['id'] for r in rows}
    try: yield
    finally: _local.intake_ids=previous


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def _h(piece):
    return hashlib.sha1(piece.encode("utf-8")).hexdigest()[:10]


def prompt_index(text):
    """提示的每個位置都取一個片段，回傳雜湊集合（比對用，不保存）。"""
    t = _norm(text)
    if len(t) < WINDOW:
        return {_h(t)} if len(t) >= 8 else set()
    return {_h(t[i:i + WINDOW]) for i in range(len(t) - WINDOW + 1)}


def fingerprint(text):
    """來源的片段雜湊（每隔 STRIDE 個字取一個）。只存雜湊，不存內容。"""
    t = _norm(text)[:MAX_SOURCE]
    if len(t) < 8:
        return []
    if len(t) < WINDOW:
        return [_h(t)]
    return list(dict.fromkeys(_h(t[i:i + WINDOW]) for i in range(0, len(t) - WINDOW + 1, STRIDE)))


def matched(fp, index):
    """來源的片段有沒有出現在提示裡。短的來源一個片段就算，長的要兩個以上，避免常見句子誤判。"""
    if not fp:
        return False
    hits = 0
    need = 1 if len(fp) <= 4 else 2
    for h in fp:
        if h in index:
            hits += 1
            if hits >= need:
                return True
    return False


# ---------- 流程範圍 ----------
@contextlib.contextmanager
def flow():
    """同一個流程裡的模型輸出會成為後續呼叫的來源。可以巢狀，內層的來源也會回到外層。"""
    stack = getattr(_local, "stack", None)
    if stack is None:
        stack = _local.stack = []
    stack.append(set())
    try:
        yield stack[-1]
    finally:
        refs = stack.pop()
        if stack:
            stack[-1] |= refs


def in_flow():
    return bool(getattr(_local, "stack", None))


def flow_refs():
    stack = getattr(_local, "stack", None) or []
    out = set()
    for s in stack:
        out |= s
    return out


def note(ref):
    """把一個來源加入目前的流程範圍（不在流程裡就不做事）。"""
    stack = getattr(_local, "stack", None)
    if stack:
        stack[-1].add(ref)


# ---------- 讀取登記（移植中的舊流程自動宣告） ----------
@contextlib.contextmanager
def reading():
    """在這個範圍裡，組合提示時讀進來的文件會被登記，模型呼叫沒有另外宣告時就以登記的內容當作宣告。
    宣告後，內容比對找到但沒有登記的資料一樣會被拒絕。"""
    prev = getattr(_local, "reads", None)
    _local.reads = set()
    try:
        yield _local.reads
    finally:
        _local.reads = prev


def read(ref):
    reads = getattr(_local, "reads", None)
    if reads is not None:
        reads.add(ref)


def reads():
    r = getattr(_local, "reads", None)
    return None if r is None else set(r)


# ---------- 展開與歸屬 ----------
def parse(ref):
    m = REF.match(str(ref or "").strip())
    if not m:
        raise SourceError(f"資料來源格式不對：{ref}（例如 document:3、version:12、call:7）")
    return m.group(1), int(m.group(2))


def _origin(kind, item_id):
    """回傳 (原始來源清單, 專題編號)。原始來源是 document、submission、version。"""
    if kind == "document":
        r = db.query("SELECT project_id FROM documents WHERE id=?", (item_id,))
        return ([f"document:{item_id}"], r[0]["project_id"]) if r else (None, None)
    if kind == "submission":
        r = db.query("SELECT project_id FROM submissions WHERE id=?", (item_id,))
        return ([f"submission:{item_id}"], r[0]["project_id"]) if r else (None, None)
    if kind == "version":
        r = db.query("SELECT d.project_id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                     " WHERE v.id=?", (item_id,))
        return ([f"version:{item_id}"], r[0]["project_id"]) if r else (None, None)
    if kind == "section":
        r = db.query("SELECT version_id FROM version_sections WHERE id=?", (item_id,))
        return _origin("version", r[0]["version_id"]) if r else (None, None)
    if kind == "upload" and item_id in getattr(_local,'intake_ids',set()):
        r=db.query("SELECT id FROM uploads WHERE id=? AND project_id IS NULL AND purpose='專題預覽' AND removed_at IS NULL AND text_status='已擷取'",(item_id,))
        if r: return [f"upload:{item_id}"],None
    if kind == "upload":  # 附件：沒有歸到專題、已經移除或讀不到文字的不能當來源
        r = db.query("SELECT project_id FROM uploads WHERE id=? AND project_id IS NOT NULL AND removed_at IS NULL"
                     " AND text_status='已擷取'", (item_id,))
        return ([f"upload:{item_id}"], r[0]["project_id"]) if r else (None, None)
    if kind == "call":
        r = db.query("SELECT resolved_sources, status FROM model_calls WHERE id=?", (item_id,))
        if not r or r[0]["status"] != "成功":
            return None, None
        return json.loads(r[0]["resolved_sources"] or "[]"), None
    return None, None


def resolve(refs):
    """把宣告與流程範圍的來源展開成原始來源。回傳 {原始來源: 專題編號}。不存在的來源丟出 SourceError。"""
    out = {}
    for ref in refs:
        kind, item_id = parse(ref)
        origins, pid = _origin(kind, item_id)
        if origins is None:
            raise SourceError(f"找不到宣告的資料來源 {ref}")
        for o in origins:
            if o in out:
                continue
            if kind == "call":  # 呼叫紀錄只存原始來源，專題要從原始來源查
                _, opid = _origin(*parse(o))
                out[o] = opid
            else:
                out[o] = pid
    return out


def project_of(ref):
    kind, item_id = parse(ref)
    origins, pid = _origin(kind, item_id)
    return pid


# ---------- 內容比對（第二道檢查） ----------
def detect(prompt):
    """比對提示裡出現了哪些資料：全部專題的文件、成果、成果版本，以及過去模型輸出（指紋）。
    回傳 {"direct": {原始來源: 專題}, "calls": [call 編號]}。"""
    index = prompt_index(prompt)
    direct, calls = {}, []
    if not index:
        return {"direct": direct, "calls": calls}
    for d in db.query("SELECT id, project_id, text FROM documents"):
        if matched(fingerprint(d["text"]), index):
            direct[f"document:{d['id']}"] = d["project_id"]
    for s in db.query("SELECT id, project_id, text FROM submissions"):
        if matched(fingerprint(s["text"]), index):
            direct[f"submission:{s['id']}"] = s["project_id"]
    for v in db.query("SELECT v.id, v.text_content, d.project_id FROM deliverable_versions v"
                      " JOIN deliverables d ON d.id=v.deliverable_id WHERE v.text_content IS NOT NULL"):
        if matched(fingerprint(v["text_content"]), index):
            direct[f"version:{v['id']}"] = v["project_id"]
    for v in db.query("SELECT s.version_id, group_concat(s.text, '') AS text, d.project_id FROM version_sections s"
                      " JOIN deliverable_versions v ON v.id=s.version_id JOIN deliverables d ON d.id=v.deliverable_id"
                      " GROUP BY s.version_id"):  # 檔案型成果版本：用切好的段落比對
        if f"version:{v['version_id']}" not in direct and matched(fingerprint(v["text"]), index):
            direct[f"version:{v['version_id']}"] = v["project_id"]
    for u in db.query("SELECT id, project_id, text FROM uploads WHERE text IS NOT NULL AND removed_at IS NULL"):
        if matched(fingerprint(u["text"]), index):  # 沒有歸到專題的附件，專題是 None，閘門會當成不明來源拒絕
            direct[f"upload:{u['id']}"] = u["project_id"]
    for c in db.query("SELECT id, output_fingerprint FROM model_calls WHERE output_fingerprint IS NOT NULL"
                      " AND status='成功'"):
        if matched(json.loads(c["output_fingerprint"]), index):
            calls.append(c["id"])
    return {"direct": direct, "calls": calls}


def linked_refs(pid, matches, *, conversation=None, through=None, version=None):
    """Lineage only, never load extra content or grant permission. Callers still use the gate."""
    direct = matches["direct"]
    refs = set()
    if not pid:
        return refs
    if conversation is not None:
        from core import chat_review
        refs.update(chat_review.linked_versions(pid, conversation, through, direct))
        rows = db.query(
            "SELECT DISTINCT u.id FROM uploads u JOIN message_attachments a ON a.upload_id=u.id "
            "JOIN messages m ON m.id=a.message_id JOIN conversations c ON c.id=m.conversation_id "
            "WHERE c.id=? AND c.project_id=? AND m.id<=? AND m.role='user' AND u.project_id=? "
            "AND u.purpose='對話附件' AND u.removed_at IS NULL AND u.text_status='已擷取'",
            (conversation, pid, through, pid))
        refs.update(f"upload:{r['id']}" for r in rows if direct.get(f"upload:{r['id']}")==pid)
    if version is not None:
        # A submitted file and its conversation upload can share text with the PDF copy.
        # Earlier uploads and the supplement may be separate messages in that conversation.
        for row in db.query("SELECT DISTINCT m.conversation_id FROM messages m "
                            "JOIN jobs j ON json_extract(j.payload,'$.chat_source')=m.id "
                            "JOIN conversations c ON c.id=m.conversation_id "
                            "WHERE j.project_id=? AND c.project_id=? AND m.role='user' "
                            "AND json_extract(j.payload,'$.version_id')=?", (pid,pid,version)):
            refs.update(linked_refs(pid, {"direct":direct,"calls":[]},
                                    conversation=row["conversation_id"], through=2**63-1))
        for row in db.query("SELECT v.id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id "
                            "JOIN deliverable_versions base ON base.deliverable_id=v.deliverable_id "
                            "AND base.sha256=v.sha256 AND length(base.sha256)>0 WHERE base.id=? AND d.project_id=?",
                            (version,pid)):
            ref=f"version:{row['id']}"
            if direct.get(ref)==pid:
                refs.add(ref)
        for row in db.query("SELECT id FROM uploads WHERE project_id=? AND document_id IS NOT NULL "
                            "AND removed_at IS NULL AND text_status='已擷取'",(pid,)):
            ref = f"upload:{row['id']}"
            if direct.get(ref)==pid:
                refs.add(ref)
        refs.update(ref for ref,owner in direct.items() if owner==pid and ref.startswith("document:"))
    # The gate expands the *whole* lineage of matching previous output, including
    # sources not literally quoted. Local lineage does not require a cloud grant.
    for call in matches["calls"]:
        ref = f"call:{call}"
        origins = resolve([ref])
        if origins and all(owner==pid for owner in origins.values()) and db.query(
                "SELECT 1 FROM model_calls WHERE id=? AND project_id=? AND status='成功'", (call,pid)):
            refs.add(ref)
    return refs
