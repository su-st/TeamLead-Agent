"""工作紀錄：每一筆都標示真實來源、資訊時間與可信程度。

可信程度：已核驗（成果版本、Agent 實際執行、GitHub）、原始紀錄、轉述（例如組長在對話中說的）、推測。
轉述與推測不能當成已驗證的事實（資料庫會擋）。共編文件、GitHub、組內討論、外部 AI、學習平台要先授權（資料庫會擋）。
"""
import db
from core.tx import transaction

SOURCE_LABEL = {"與你的對話": "與你的對話"}


def add(project_id, summary, source_type, *, task_id=None, member_id=None, kind="進展", source_label=None, source_ref=None,
        source_time=None, evidence="原始紀錄", version_id=None, job_id=None, recorded_by="主控Agent", conn=None):
    with transaction(conn=conn) as c:
        return c.execute("INSERT INTO work_records (project_id, task_id, member_id, summary, kind, source_type, source_label,"
                         " source_ref, source_time, evidence, version_id, job_id, recorded_by, recorded_at)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (project_id, task_id, member_id, summary, kind, source_type, source_label, source_ref,
                          source_time or db.now(), evidence, version_id, job_id, recorded_by, db.now())).lastrowid


def for_task(task_id, member_id=None):
    sql = "SELECT * FROM work_records WHERE task_id=?" + (" AND (member_id=? OR member_id IS NULL)" if member_id else "")
    return db.query(sql + " ORDER BY source_time DESC, id DESC", (task_id, member_id) if member_id else (task_id,))
