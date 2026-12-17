"""課程要求檢索（RAG 的檢索端）：依課程分開、只取相關段落、標示出處。

- 只索引老師的課程資料（作業要求、評分標準、範本、老師回饋），組員成果與討論資料不放進索引
- 索引是衍生資料，放在資料夾裡的 search_index.db，不在正式資料庫的結構裡，隨時可以刪掉重建
  （學期結束刪除或去識別時，索引與快取一起處理）。每次檢索前會依文件內容的雜湊值同步，文件改了或刪了索引就跟著變
- 使用 SQLite FTS5 的 trigram 分詞（中文不用另外斷詞）。這台電腦的 SQLite 沒有 FTS5 時改用程式比對，結果相同但比較慢
- 每筆結果都帶 document:N 的來源，對話引擎直接把它當成宣告的資料來源交給閘道檢查
- 必要規則由程式帶入：評分標準一定會附上（不靠模型決定要不要查），其他段落依相關程度
"""
import hashlib
import re
import sqlite3
from contextlib import closing

import db

COURSE_TYPES = ("作業要求", "評分標準", "範本", "老師回饋")
CHUNK = 320
OVERLAP = 60
INDEX_NAME = "search_index.db"
_FTS = None


def index_path():
    return db.DATA_DIR / INDEX_NAME


def fts_available():
    global _FTS
    if _FTS is None:
        try:
            with closing(sqlite3.connect(":memory:")) as c:
                c.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
            _FTS = True
        except sqlite3.OperationalError:
            _FTS = False
    return _FTS


def _open():
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(index_path(), timeout=5)
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE IF NOT EXISTS docs (document_id INTEGER PRIMARY KEY, project_id INTEGER, stage TEXT, filename TEXT,
                                         doc_type TEXT, sha TEXT);
        CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER, project_id INTEGER,
                                           stage TEXT, doc_type TEXT, filename TEXT, seq INTEGER, text TEXT);
        CREATE INDEX IF NOT EXISTS ix_chunks_project ON chunks(project_id);
    """)
    if fts_available():
        c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(text, content='chunks', content_rowid='id',"
                  " tokenize='trigram')")
    return c


def split(text):
    """依段落切成約 320 字的片段，相鄰片段重疊 60 字，避免一句話被切斷後找不到。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n(?=[一二三四五六七八九十\d]+[、.．)）])", text or "") if p.strip()]
    out, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 1 <= CHUNK:
            cur = (cur + "\n" + p).strip()
            continue
        if cur:
            out.append(cur)
        while len(p) > CHUNK:
            out.append(p[:CHUNK])
            p = p[CHUNK - OVERLAP:]
        cur = p
    if cur:
        out.append(cur)
    return out


def _doc_type(d):
    types = db.doc_types(d)
    for t in COURSE_TYPES:
        if t in types:
            return t
    return None


def sync(project_id=None):
    """依文件內容同步索引。回傳 (新增或更新的文件數, 移除的文件數)。"""
    where, args = "", ()
    if project_id:
        where, args = " WHERE project_id=?", (project_id,)
    docs = {}
    for d in db.query("SELECT id, project_id, stage, filename, doc_type, text FROM documents" + where, args):
        t = _doc_type(d)
        if t and "名單" not in db.doc_types(d) and (d["text"] or "").strip():
            docs[d["id"]] = (d, t, hashlib.sha256((d["text"] or "").encode("utf-8")).hexdigest())
    changed = removed = 0
    with closing(_open()) as c:
        with c:
            known = {r["document_id"]: r["sha"] for r in c.execute("SELECT document_id, sha FROM docs" + where, args)}
            for did in set(known) - set(docs):
                _drop(c, did)
                removed += 1
            for did, (d, t, sha) in docs.items():
                if known.get(did) == sha:
                    continue
                _drop(c, did)
                for i, piece in enumerate(split(d["text"]), 1):
                    cur = c.execute("INSERT INTO chunks (document_id, project_id, stage, doc_type, filename, seq, text)"
                                    " VALUES (?,?,?,?,?,?,?)", (did, d["project_id"], d["stage"], t, d["filename"], i, piece))
                    if fts_available():
                        c.execute("INSERT INTO chunk_fts (rowid, text) VALUES (?,?)", (cur.lastrowid, piece))
                c.execute("INSERT OR REPLACE INTO docs (document_id, project_id, stage, filename, doc_type, sha) VALUES (?,?,?,?,?,?)",
                          (did, d["project_id"], d["stage"], d["filename"], t, sha))
                changed += 1
    return changed, removed


def _drop(c, did):
    if fts_available():
        for r in c.execute("SELECT id, text FROM chunks WHERE document_id=?", (did,)).fetchall():
            c.execute("INSERT INTO chunk_fts (chunk_fts, rowid, text) VALUES ('delete', ?, ?)", (r["id"], r["text"]))
    c.execute("DELETE FROM chunks WHERE document_id=?", (did,))
    c.execute("DELETE FROM docs WHERE document_id=?", (did,))


def _grams(query):
    q = re.sub(r"\s+", "", query or "")
    q = re.sub(r"[，。？！、：；,.?!:;「」『』（）()\[\]【】\"'…]", " ", q)
    grams = []
    for part in q.split():
        if len(part) < 3:
            continue
        grams += [part[i:i + 3] for i in range(len(part) - 2)]
    return list(dict.fromkeys(grams))[:60]


def search(project_id, query, stage=None, limit=5):
    """找出這個專題（同一門課）課程資料裡和問題相關的段落。回傳 [{ref, document_id, filename, doc_type, stage, seq, text, score}]。"""
    sync(project_id)
    grams = _grams(query)
    if not grams:
        return []
    with closing(_open()) as c:
        if fts_available():
            expr = " OR ".join('"' + g.replace('"', '""') + '"' for g in grams)
            sql = ("SELECT ch.*, bm25(chunk_fts) AS rank FROM chunk_fts JOIN chunks ch ON ch.id = chunk_fts.rowid"
                   " WHERE chunk_fts MATCH ? AND ch.project_id=?" + (" AND ch.stage=?" if stage else "") + " ORDER BY rank LIMIT ?")
            rows = c.execute(sql, (expr, project_id, *([stage] if stage else []), limit)).fetchall()
            out = [dict(r, score=round(-r["rank"], 3)) for r in rows]
        else:
            rows = c.execute("SELECT * FROM chunks WHERE project_id=?" + (" AND stage=?" if stage else ""),
                             (project_id, *([stage] if stage else []))).fetchall()
            scored = [(sum(1 for g in grams if g in r["text"]), r) for r in rows]
            out = [dict(r, score=float(s)) for s, r in sorted(scored, key=lambda x: -x[0]) if s > 0][:limit]
    return [{"ref": f"document:{r['document_id']}", "document_id": r["document_id"], "filename": r["filename"],
             "doc_type": r["doc_type"], "stage": r["stage"], "seq": r["seq"], "text": r["text"], "score": r["score"]} for r in out]


def required(project_id, stage=None, limit=3):
    """一定要帶入的規則：評分標準的前幾段（程式決定，不靠模型判斷要不要查）。"""
    sync(project_id)
    with closing(_open()) as c:
        rows = c.execute("SELECT * FROM chunks WHERE project_id=? AND doc_type='評分標準'" + (" AND stage=?" if stage else "")
                         + " ORDER BY document_id, seq LIMIT ?", (project_id, *([stage] if stage else []), limit)).fetchall()
    return [{"ref": f"document:{r['document_id']}", "document_id": r["document_id"], "filename": r["filename"],
             "doc_type": r["doc_type"], "stage": r["stage"], "seq": r["seq"], "text": r["text"], "score": None, "required": True}
            for r in rows]


def drop_index():
    """刪除整份索引（學期結束清理或索引損壞時），下次檢索會從文件重建。"""
    p = index_path()
    for f in (p, p.with_name(p.name + "-journal"), p.with_name(p.name + "-wal"), p.with_name(p.name + "-shm")):
        if f.exists():
            f.unlink()


def assignment_basis(pid,stage):
    """A bounded first excerpt of explicitly permitted same-stage requirements.
    Include it in both the visible evidence and the declaration, never infer
    permission from the gateway's fingerprint matches.
    """
    from core import permissions, formal
    if not stage:
        return []
    sync(pid)
    with closing(_open()) as c:
        rows=c.execute("SELECT * FROM chunks WHERE project_id=? AND stage=? AND doc_type='作業要求' "
                       "ORDER BY document_id DESC,seq LIMIT 2",(pid,stage)).fetchall()
    return [dict(ref=f"document:{r['document_id']}",document_id=r["document_id"],filename=r["filename"],
                 doc_type=r["doc_type"],stage=stage,seq=r["seq"],text=r["text"],score=None,required=True)
            for r in rows if formal.enabled() or permissions.allowed("send:content",f"document:{r['document_id']}")]
