"""組長對審核結果的處理：標記、漏報、退回。三者是不同的資料，不混在一個欄位。

- 標記（review_marks）：對審核項目或風格建議的處理，採納、拒絕、調整後採用、誤判、未決。改變決定時新增一筆並指向舊的
- 判斷結果與更正：仍然在 acceptance_results，標記不會自動改變正式驗收（誤判要另外更正判斷，並寫理由與依據）
- 漏報（missed_issues）：審核沒有發現的問題。可以連到一筆驗收更正（例如把已達成改為未達成），
  更正會讓已經確認的正式完成需要重新核驗，不能用漏報繞過正式確認
- 退回（task_returns）：真的退回給負責人，有原因分類（偏題、缺漏、其他）與約定回覆期限。產生退回說明草稿不算退回
每個動作都會記錄成效評估事件（見 core/evaluation.py）。
"""
from datetime import date

import db
from core import acceptance, evaluation, events
from core.tx import RuleViolation, transaction

MARKS = ("採納", "拒絕", "調整後採用", "誤判", "未決")
RETURN_CATEGORIES = ("偏題", "缺漏", "其他")


def _data_type_for_review(review_id):
    r = db.query("SELECT model FROM reviews WHERE id=?", (review_id,))
    return "模擬" if r and r[0]["model"] == "mock" else evaluation.current_type()


def current_mark(*, review_item_id=None, style_suggestion_id=None):
    col, val = ("review_item_id", review_item_id) if review_item_id else ("style_suggestion_id", style_suggestion_id)
    rows = db.query(f"SELECT * FROM review_marks m WHERE {col}=? AND NOT EXISTS"
                    " (SELECT 1 FROM review_marks x WHERE x.supersedes_id=m.id) ORDER BY id DESC LIMIT 1", (val,))
    return rows[0] if rows else None


def mark_item(item_id, mark, by="組長", note=None, adjusted_text=None):
    """標記審核項目。誤判要寫原因，調整後採用要寫實際採用的內容。"""
    if mark not in MARKS:
        raise RuleViolation(f"標記只能是：{'、'.join(MARKS)}")
    item = db.query("SELECT i.*, r.id AS rid, d.project_id FROM review_items i JOIN reviews r ON r.id=i.review_id"
                    " JOIN deliverable_versions v ON v.id=r.version_id JOIN deliverables d ON d.id=v.deliverable_id"
                    " WHERE i.id=?", (item_id,))
    if not item:
        raise RuleViolation("找不到這個審核項目。")
    item = item[0]
    _check(mark, note, adjusted_text, has_suggestion=bool((item["suggestion"] or "").strip()))
    prev = current_mark(review_item_id=item_id)
    with transaction() as c:
        mid = c.execute("INSERT INTO review_marks (review_item_id, mark, note, adjusted_text, supersedes_id, marked_by, marked_at)"
                        " VALUES (?,?,?,?,?,?,?)", (item_id, mark, (note or "").strip() or None,
                                                    (adjusted_text or "").strip() or None, prev["id"] if prev else None,
                                                    by, db.now())).lastrowid
    evaluation.review_item_marked(item, mark, item["project_id"], _data_type_for_review(item["rid"]))
    return mid


def mark_style(style_id, mark, by="組長", note=None, adjusted_text=None):
    if mark not in MARKS:
        raise RuleViolation(f"標記只能是：{'、'.join(MARKS)}")
    s = db.query("SELECT s.*, d.project_id FROM style_suggestions s JOIN deliverable_versions v ON v.id=s.version_id"
                 " JOIN deliverables d ON d.id=v.deliverable_id WHERE s.id=?", (style_id,))
    if not s:
        raise RuleViolation("找不到這個風格建議。")
    s = s[0]
    _check(mark, note, adjusted_text, has_suggestion=True)
    prev = current_mark(style_suggestion_id=style_id)
    with transaction() as c:
        mid = c.execute("INSERT INTO review_marks (style_suggestion_id, mark, note, adjusted_text, supersedes_id, marked_by,"
                        " marked_at) VALUES (?,?,?,?,?,?,?)", (style_id, mark, (note or "").strip() or None,
                                                               (adjusted_text or "").strip() or None,
                                                               prev["id"] if prev else None, by, db.now())).lastrowid
    evaluation.style_marked(style_id, mark, s["project_id"], _data_type_for_review(s["review_id"]))
    return mid


def _check(mark, note, adjusted_text, has_suggestion):
    if mark == "誤判" and not (note or "").strip():
        raise RuleViolation("標記誤判要寫原因。")
    if mark == "調整後採用" and not ((adjusted_text or "").strip() or (note or "").strip()):
        raise RuleViolation("調整後採用要寫實際採用的內容。")
    if mark in ("採納", "拒絕", "調整後採用") and not has_suggestion:
        raise RuleViolation("這個項目沒有修改建議，可以標記誤判或未決，判斷本身請用更正。")


def report_missed(version_id, task_id, description, by="組長", *, criterion_id=None, evidence=None, correct_to=None,
                  reason=None):
    """回報漏報：審核沒有發現的問題。correct_to 給「未達成」或「無法判定」時，同時更正那一項驗收標準的判斷，
    已經確認的正式完成會因此需要重新核驗。"""
    if not (description or "").strip():
        raise RuleViolation("請寫出漏掉的問題。")
    correction = None
    if correct_to:
        if not criterion_id:
            raise RuleViolation("要更正判斷，請指定是哪一項驗收標準。")
        cur = db.query("SELECT id FROM acceptance_results WHERE criterion_id=? AND version_id=? AND superseded_at IS NULL",
                       (criterion_id, version_id))
        why = (reason or "").strip() or f"組長回報漏報：{description.strip()}"
        if cur:
            correction = acceptance.correct_result(cur[0]["id"], correct_to, by, why, basis_note=evidence)
        else:
            correction = acceptance.record_result(task_id, criterion_id, version_id, correct_to, by, reason=why,
                                                  basis_note=evidence)
    with transaction() as c:
        mid = c.execute("INSERT INTO missed_issues (version_id, task_id, criterion_id, description, evidence, correction_id,"
                        " reported_by, reported_at) VALUES (?,?,?,?,?,?,?,?)",
                        (version_id, task_id, criterion_id, description.strip(), evidence, correction, by, db.now())).lastrowid
    pid = db.query("SELECT project_id FROM tasks WHERE id=?", (task_id,))[0]["project_id"]
    rv = db.query("SELECT id FROM reviews WHERE version_id=? AND reviewer='審核Agent' ORDER BY id DESC LIMIT 1", (version_id,))
    evaluation.missed(mid, pid, _data_type_for_review(rv[0]["id"]) if rv else evaluation.current_type())
    return mid


def validate_return(category, note=None, reply_due=None, task_id=None, version_id=None):
    """退回的必要內容檢查（不寫入）。統一確認與審核畫面在取得決定權之前都先呼叫，驗證沒過時不做任何決定。"""
    if category not in RETURN_CATEGORIES:
        raise RuleViolation(f"退回原因只能是：{'、'.join(RETURN_CATEGORIES)}")
    if category == "其他" and not (note or "").strip():
        raise RuleViolation("退回原因是「其他」時請寫說明。")
    if reply_due:
        try:
            due = date.fromisoformat(str(reply_due))
        except ValueError:
            raise RuleViolation("回覆期限的日期格式不對（YYYY-MM-DD）。")
        if due < date.fromisoformat(db.now()[:10]):
            raise RuleViolation("回覆期限不能早於今天。")
    if task_id is not None:
        if not db.query("SELECT 1 FROM tasks WHERE id=?", (task_id,)):
            raise RuleViolation("找不到這個任務。")
        if version_id and not db.query("SELECT 1 FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id="
                                       "v.deliverable_id WHERE v.id=? AND dt.task_id=?", (version_id, task_id)):
            raise RuleViolation("這個成果版本沒有對應這個任務。")


def insert_return(c, task_id, category, by, *, version_id=None, note=None, reply_due=None, confirmation_id=None):
    """在呼叫端的交易裡寫入退回紀錄。同一個確認已經有退回紀錄時回傳原本那一筆（對帳重做不會重複）。"""
    if confirmation_id is not None:
        old = c.execute("SELECT id FROM task_returns WHERE confirmation_id=?", (confirmation_id,)).fetchone()
        if old:
            return old["id"], False
    rid = c.execute("INSERT INTO task_returns (task_id, version_id, category, note, reply_due, returned_by, returned_at, confirmation_id)"
                    " VALUES (?,?,?,?,?,?,?,?)", (task_id, version_id, category, (note or "").strip() or None,
                                                str(reply_due) if reply_due else None, by, db.now(), confirmation_id)).lastrowid
    return rid, True


def after_return(task_id, rid, category, version_id=None, note=None, reply_due=None):
    """退回紀錄寫入後的通知與評估事件（都有去重鍵，重做不會重複）。"""
    t = db.query("SELECT * FROM tasks WHERE id=?", (task_id,))[0]
    rv = db.query("SELECT id FROM reviews WHERE version_id=? AND reviewer='審核Agent' ORDER BY id DESC LIMIT 1",
                  (version_id,)) if version_id else []
    dt = _data_type_for_review(rv[0]["id"]) if rv else evaluation.current_type()
    evaluation.task_returned(task_id, rid, category, t["project_id"], dt)
    events.emit(f"已退回「{t['name']}」（{category}）" + (f"，約定 {reply_due} 前回覆" if reply_due else ""), "退回",
                project_id=t["project_id"], task_id=task_id, detail=note, dedup_key=f"return:{rid}")


def return_task(task_id, category, by="組長", *, version_id=None, note=None, reply_due=None):
    """真的把任務退回給負責人（不是產生草稿）。原因分類：偏題、缺漏、其他。約定回覆期限不能早於今天。"""
    validate_return(category, note, reply_due, task_id, version_id)
    with transaction() as c:
        rid, _ = insert_return(c, task_id, category, by, version_id=version_id, note=note, reply_due=reply_due)
    after_return(task_id, rid, category, version_id, note, reply_due)
    return rid


def close_return(return_id, reason, by="組長"):
    if not (reason or "").strip():
        raise RuleViolation("請寫結案原因，例如已補上缺漏。")
    with transaction() as c:
        cur = c.execute("UPDATE task_returns SET closed_at=?, close_reason=? WHERE id=? AND closed_at IS NULL",
                        (db.now(), reason.strip(), return_id))
        if cur.rowcount != 1:
            raise RuleViolation("這筆退回已經結案或不存在。")


def open_returns(project_id=None, task_id=None):
    sql = "SELECT r.*, t.name AS task_name, t.project_id FROM task_returns r JOIN tasks t ON t.id=r.task_id WHERE r.closed_at IS NULL"
    args = []
    if project_id:
        sql += " AND t.project_id=?"
        args.append(project_id)
    if task_id:
        sql += " AND r.task_id=?"
        args.append(task_id)
    return db.query(sql + " ORDER BY r.id", tuple(args))


def overdue_replies(today=None):
    """約定回覆期限已過、還沒結案的退回（給預警與提醒用）。"""
    today = str(today or db.now()[:10])
    return [r for r in open_returns() if r["reply_due"] and r["reply_due"] < today]
