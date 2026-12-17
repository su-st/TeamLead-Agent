"""新核心收件：成果版本切段、段落對應任務、讀不到檔案時通知組長。

切段沿用舊版已驗證的規則（review_tools.chunk、map_report）：Word 依章節，簡報與 PDF 依頁，ipynb 依儲存格。
自然語言定稿依章節標題切。段落存在 version_sections，每段記下對應的任務與是誰對應的（程式、組長），
審核時每個任務只送它負責的段落。組長改對應會留下紀錄，之後需要重新審核受影響的任務。
"""
import re

import db
from core import events
from core.tx import RuleViolation, transaction

CHAPTER_LINE = re.compile(r"^\s*(摘要|abstract|參考文獻|references|附錄\s*[A-ZＡ-Ｚ一二三四五]?|"
                          r"[壹貳參叁肆伍陸柒捌玖拾][、.．]|第\s*[一二三四五六七八九十\d]+\s*章)", re.I)


class Unreadable(RuleViolation):
    """讀不到成果的文字內容。"""


def _version(version_id):
    rows = db.query("SELECT v.*, f.rel_path, f.original_name, d.project_id, d.name AS deliverable_name"
                    " FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                    " LEFT JOIN files f ON f.id=v.file_id WHERE v.id=?", (version_id,))
    if not rows:
        raise RuleViolation("找不到這個成果版本。")
    return rows[0]


def split_text(text, title="全文"):
    """自然語言定稿依章節標題切段，沒有章節標題就整份一段。"""
    parts, cur_title, cur = [], None, []
    for line in (text or "").splitlines():
        if CHAPTER_LINE.match(line) and len(line.strip()) <= 40:
            if cur and "".join(cur).strip():
                parts.append({"title": cur_title or "開頭", "text": "\n".join(cur).strip()})
            cur_title, cur = line.strip(), []
        else:
            cur.append(line)
    if cur and "".join(cur).strip():
        parts.append({"title": cur_title or (title if not parts else "開頭"), "text": "\n".join(cur).strip()})
    return parts or [{"title": title, "text": (text or "").strip()}]


def extract(version_id):
    """讀出成果版本的段落。讀不到時丟出 Unreadable，並通知組長（同一個版本只通知一次）。"""
    v = _version(version_id)
    try:
        if v["rel_path"]:
            import review_tools as rt
            data = db.file_path(v["rel_path"]).read_bytes()
            chunks = rt.chunk(v["original_name"], data)
        else:
            chunks = split_text(v["text_content"], v["deliverable_name"])
        chunks = [c for c in chunks if (c.get("text") or "").strip()]
        if not chunks:
            raise ValueError("沒有文字內容")
    except Exception as e:
        name = v["original_name"] or v["deliverable_name"]
        notify_unreadable(v["project_id"], name, f"version:{version_id}", f"{type(e).__name__}：{e}"[:200])
        raise Unreadable(f"「{name}」無法讀取文字內容，無法審核。請確認檔案沒有損壞或加密，或改交可以讀取的格式。") from e
    return chunks


def notify_unreadable(project_id, name, key, reason=""):
    """檔案無法讀取：產生待處理事項並排入通知（期中承諾：立即通知組長）。"""
    from core import notifications
    eid = events.emit(f"「{name}」無法讀取", "檔案無法讀取", project_id=project_id, needs_action=True,
                      detail="系統讀不到這個檔案的文字內容，沒有審核，也不會當成已交件或已完成。"
                             + (f"原因：{reason}" if reason else ""), dedup_key=f"unreadable:{key}")
    notifications.enqueue(eid)
    return eid


def linked_tasks(version_id):
    return db.query("SELECT t.* FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id=v.deliverable_id"
                    " JOIN tasks t ON t.id=dt.task_id WHERE v.id=? AND t.removed_at IS NULL ORDER BY t.id", (version_id,))


def build_sections(version_id):
    """切段並對應任務。已經切過就直接回傳（同一個版本的段落只建立一次）。"""
    rows = sections(version_id)
    if rows:
        return rows
    chunks = extract(version_id)
    tasks = linked_tasks(version_id)
    mapping = {}
    if len(tasks) == 1:
        mapping = {i: tasks[0]["id"] for i in range(len(chunks))}
    elif tasks:
        import review_tools as rt
        by_code, _ = rt.map_report(chunks, [dict(t) for t in tasks])
        code_to_id = {t["code"]: t["id"] for t in tasks}
        for code, idx in by_code.items():
            for i in idx:
                mapping.setdefault(i, code_to_id.get(code))  # 一段對到多個任務時先對第一個，組長可以改
    with transaction() as c:
        if c.execute("SELECT 1 FROM version_sections WHERE version_id=?", (version_id,)).fetchone():
            pass  # 另一個工作同時切好了
        else:
            for i, ch in enumerate(chunks):
                tid = mapping.get(i)
                c.execute("INSERT INTO version_sections (version_id, seq, title, text, task_id, mapped_by, created_at)"
                          " VALUES (?,?,?,?,?,?,?)", (version_id, i + 1, ch["title"][:200], ch["text"], tid,
                                                      "程式" if tid else "未對應", db.now()))
    return sections(version_id)


def sections(version_id):
    return db.query("SELECT * FROM version_sections WHERE version_id=? ORDER BY seq", (version_id,))


def sections_for_task(version_id, task_id):
    """這個任務要審核的段落。有對應就只用對應的，整份都沒有對應到這個任務時用全部（並標示）。"""
    rows = build_sections(version_id)
    mine = [r for r in rows if r["task_id"] == task_id]
    return (mine, False) if mine else (rows, True)


def remap(section_id, task_id, by="組長"):
    """組長修改段落對應的任務。任務必須對應這份成果。回傳受影響的任務（需要重新審核）。"""
    with transaction() as c:
        s = c.execute("SELECT * FROM version_sections WHERE id=?", (section_id,)).fetchone()
        if not s:
            raise RuleViolation("找不到這個段落。")
        if task_id is not None and not c.execute(
                "SELECT 1 FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id=v.deliverable_id"
                " WHERE v.id=? AND dt.task_id=?", (s["version_id"], task_id)).fetchone():
            raise RuleViolation("這個任務沒有對應這份成果。")
        c.execute("UPDATE version_sections SET task_id=?, mapped_by=? WHERE id=?",
                  (task_id, "組長" if task_id else "未對應", section_id))
    return [x for x in {s["task_id"], task_id} if x]
