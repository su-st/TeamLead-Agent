"""成果、成果版本、審核與核驗紀錄。

成果版本一旦建立就不能改（資料庫觸發器擋住），要改就新增一個版本。
正式驗收與正式完成都指向確切的版本，之後回頭查得到「當時驗收的是哪一份」。
"""
import hashlib
from pathlib import Path

import db
from core import paths
from core.tx import RuleViolation, transaction

SOURCES = ("上傳", "資料夾", "Agent修改副本", "自然語言定稿")
REVIEW_RESULTS = ("達到", "部分達到", "未達到", "無法判斷")
VERIFY_RESULTS = ("通過", "不通過", "無法核驗")


def stage_id(conn, pid, stage):
    row = conn.execute("SELECT id FROM stages WHERE project_id=? AND stage=?", (pid, stage)).fetchone()
    if not row:
        raise RuleViolation(f"找不到這個專題的「{stage}」階段。")
    return row[0]


def create(pid, stage, name, task_ids, kind=None, conn=None):
    """建立一個成果並對應到任務（可以一對多）。任務必須屬於同一個專題與階段、而且還在使用。"""
    if not task_ids:
        raise RuleViolation("成果至少要對應一個任務。")
    with transaction(conn=conn) as c:
        sid = stage_id(c, pid, stage)
        for tid in task_ids:
            t = c.execute("SELECT project_id, stage, removed_at FROM tasks WHERE id=?", (tid,)).fetchone()
            if not t or t["project_id"] != pid or t["stage"] != stage or t["removed_at"]:
                raise RuleViolation(f"任務 {tid} 不屬於這個階段或已經移除。")
        cur = c.execute("INSERT INTO deliverables (project_id, stage_id, name, kind, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                        (pid, sid, name, kind, db.now(), db.now()))
        did = cur.lastrowid
        for tid in dict.fromkeys(task_ids):
            c.execute("INSERT INTO deliverable_tasks (deliverable_id, task_id) VALUES (?,?)", (did, tid))
        return did


def link_task(deliverable_id, task_id):
    """讓一份成果也對應另一個任務。那個任務已經正式完成的話，會被標記需要重新核驗。"""
    with transaction() as c:
        d = c.execute("SELECT d.project_id, s.stage FROM deliverables d JOIN stages s ON s.id=d.stage_id WHERE d.id=?",
                      (deliverable_id,)).fetchone()
        t = c.execute("SELECT project_id, stage, removed_at FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not d or not t or (t["project_id"], t["stage"]) != (d["project_id"], d["stage"]) or t["removed_at"]:
            raise RuleViolation("任務不屬於這份成果的階段或已經移除。")
        c.execute("INSERT OR IGNORE INTO deliverable_tasks (deliverable_id, task_id) VALUES (?,?)", (deliverable_id, task_id))


def cancel(deliverable_id, conn=None):
    with transaction(conn=conn) as c:
        c.execute("UPDATE deliverables SET status='已取消', updated_at=?, rev=rev+1 WHERE id=?", (db.now(), deliverable_id))


def add_version(deliverable_id, source, *, data: bytes = None, filename=None, text=None, author=None,
                based_on_id=None, legacy_submission_id=None, note=None, uploaded_by=None):
    """新增一個成果版本。可以是檔案，也可以是只有文字的「自然語言定稿」，至少要有一種。
    檔案存在 projects/<專題>/<階段>/成果版本/<成果>/ 底下，資料庫只記相對路徑與雜湊值。"""
    if source not in SOURCES:
        raise RuleViolation(f"成果來源只能是：{'、'.join(SOURCES)}")
    if data is None and not (text and text.strip()):
        raise RuleViolation("成果版本要有檔案或文字內容。")
    written = None
    try:
        with transaction() as c:
            d = c.execute("SELECT d.*, s.stage FROM deliverables d JOIN stages s ON s.id=d.stage_id WHERE d.id=?",
                          (deliverable_id,)).fetchone()
            if not d:
                raise RuleViolation("找不到這個成果。")
            if d["status"] == "已取消":
                raise RuleViolation("這個成果已經取消，不能再新增版本。")
            no = (c.execute("SELECT MAX(version_no) FROM deliverable_versions WHERE deliverable_id=?",
                            (deliverable_id,)).fetchone()[0] or 0) + 1
            file_id = None
            if data is not None:
                safe = Path(filename or "成果").name
                if safe in ("", ".", ".."):
                    raise RuleViolation("檔名不正確。")
                folder = db.DATA_DIR / "projects" / str(d["project_id"]) / d["stage"] / "成果版本" / str(deliverable_id)
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / f"v{no}_{safe}"
                rel = paths.to_stored(target, db.DATA_DIR)
                if target.exists():
                    raise RuleViolation("版本檔案已經存在，為了不覆蓋，這次沒有儲存。")
                target.write_bytes(data)
                written = target
                sha = hashlib.sha256(data).hexdigest()
                file_id = c.execute("INSERT INTO files (project_id, rel_path, sha256, size, original_name, created_at)"
                                    " VALUES (?,?,?,?,?,?)", (d["project_id"], rel, sha, len(data), safe, db.now())).lastrowid
            else:
                sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if based_on_id is not None and not c.execute("SELECT 1 FROM deliverable_versions WHERE id=? AND deliverable_id=?",
                                                         (based_on_id, deliverable_id)).fetchone():
                raise RuleViolation("新版本只能以同一個成果的版本為基礎。")
            from core import datasource  # D6b：版本建立當下的類別
            cls, rev, _ = datasource.resolve_class(c, d["project_id"])
            vid = c.execute("INSERT INTO deliverable_versions (deliverable_id, version_no, file_id, text_content, source, author,"
                            " based_on_id, legacy_submission_id, sha256, note, created_at, uploaded_by, source_class, source_rev)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (deliverable_id, no, file_id, text if data is None else None, source, author, based_on_id,
                             legacy_submission_id, sha, note, db.now(), uploaded_by, cls, rev)).lastrowid
            c.execute("UPDATE deliverables SET updated_at=?, rev=rev+1 WHERE id=?", (db.now(), deliverable_id))
            return vid
    except BaseException:
        if written and written.exists():  # 資料庫沒有寫入成功，剛存的檔案也收回，不留下沒有紀錄的檔案
            written.unlink()
        raise


def version_file(version_id):
    """版本的檔案實際位置（只在資料資料夾內）。只有文字的版本回傳 None。"""
    row = db.query("SELECT f.rel_path, f.sha256 FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id WHERE v.id=?",
                   (version_id,))
    if not row or not row[0]["rel_path"]:
        return None
    return db.file_path(row[0]["rel_path"])


def check_integrity(version_id, conn=None):
    """版本的檔案或文字有沒有被改過（和建立時的雜湊值比對）。"""
    sql = "SELECT v.*, f.rel_path FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id WHERE v.id=?"
    v = (dict(conn.execute(sql, (version_id,)).fetchone()) if conn is not None else db.query(sql, (version_id,))[0])
    if v["rel_path"]:
        try:
            data = db.file_path(v["rel_path"]).read_bytes()
        except paths.PathError as e:
            return False, str(e)
        except OSError:  # D6a：檔案不見或讀不到時是核驗不通過，不是程式錯誤
            return False, "檔案讀不到（可能被移走、刪除或被其他程式鎖住）"
    else:
        data = (v["text_content"] or "").encode("utf-8")
    ok = hashlib.sha256(data).hexdigest() == v["sha256"]
    return ok, "" if ok else "內容和建立時不同（檔案可能被改過）"


def start_review(version_id, reviewer="審核Agent", model=None, conn=None, job_id=None):
    with transaction(conn=conn) as c:
        return c.execute("INSERT INTO reviews (version_id, reviewer, model, status, started_at, job_id) VALUES (?,?,?,'進行中',?,?)",
                         (version_id, reviewer, model, db.now(), job_id)).lastrowid


def finish_review(review_id, items, error=None, conn=None):
    """記下審核結果。items：[{task_id, criterion_id, result, explanation, quote, suggestion}]。
    審核失敗時 error 寫原因，不寫任何判斷（不會把失敗當成通過）。"""
    with transaction(conn=conn) as c:
        r = c.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if not r or r["status"] != "進行中":
            raise RuleViolation("這次審核已經結束或不存在。")
        ids = []
        if error:
            c.execute("UPDATE reviews SET status='失敗', error=?, finished_at=? WHERE id=?", (error, db.now(), review_id))
            return ids
        linked = {x[0] for x in c.execute("SELECT dt.task_id FROM deliverable_versions v JOIN deliverable_tasks dt"
                                          " ON dt.deliverable_id=v.deliverable_id WHERE v.id=?", (r["version_id"],))}
        for it in items:
            if it["task_id"] not in linked:
                raise RuleViolation(f"任務 {it['task_id']} 沒有對應到這個成果，不能記錄審核結果。")
            if it["result"] not in REVIEW_RESULTS:
                raise RuleViolation(f"審核結果只能是：{'、'.join(REVIEW_RESULTS)}")
            if it.get("criterion_id"):
                owner = c.execute("SELECT task_id FROM acceptance_criteria WHERE id=?", (it["criterion_id"],)).fetchone()
                if not owner or owner[0] != it["task_id"]:
                    raise RuleViolation("驗收標準不屬於這個任務。")
            ids.append(c.execute("INSERT INTO review_items (review_id, task_id, criterion_id, result, explanation, quote, suggestion,"
                                 " created_at) VALUES (?,?,?,?,?,?,?,?)",
                                 (review_id, it["task_id"], it.get("criterion_id"), it["result"], it.get("explanation"),
                                  it.get("quote"), it.get("suggestion"), db.now())).lastrowid)
        c.execute("UPDATE reviews SET status='完成', finished_at=? WHERE id=?", (db.now(), review_id))
        return ids


def add_verification(version_id, check_name, result, evidence="", review_item_id=None, conn=None):
    """程式核驗結果（例如引文是否真的在原文裡、數字是否一致）。"""
    if result not in VERIFY_RESULTS:
        raise RuleViolation(f"核驗結果只能是：{'、'.join(VERIFY_RESULTS)}")
    with transaction(conn=conn) as c:
        # 重播相同輸入的程式核驗時不重寫相同證據。人工及逐項引文核驗另有更正鏈。
        if review_item_id is None and check_name in ("文獻對照","文獻真實性","數字與ipynb輸出","跨文件一致性"):
            prior=c.execute("SELECT id FROM verifications WHERE version_id=? AND check_name=? AND result=? AND evidence=? "
                            "AND review_item_id IS NULL ORDER BY id DESC LIMIT 1",(version_id,check_name,result,evidence)).fetchone()
            if prior:
                return prior[0]
        return c.execute("INSERT INTO verifications (version_id, review_item_id, check_name, result, evidence, created_at)"
                         " VALUES (?,?,?,?,?,?)", (version_id, review_item_id, check_name, result, evidence, db.now())).lastrowid
