"""記憶與偏好（D5，L10-2）：和寫作規則分開存放。

記憶：
- 組長的偏好（例如「回覆簡短一點」）、專題脈絡（例如「老師很重視研究方法」）、事實（例如「這組固定週三開會」）
- 全域或專題範圍。只有組長明確輸入或在對話裡明確要求「記住」才會建立，Agent 不會自己記
- 每次變動留版本，停用不刪除（學期結束處理時一起去識別）。對話情境只帶「有效」的記憶，標示來源
- 記憶不是規則：寫作規則要經過確認才生效，記憶只是背景資料，不會變成審核標準

偏好：介面與通知的設定（鍵值），只接受定義過的鍵與值，變動留紀錄。
"""
import json

import db
from core.tx import RuleViolation, StaleWrite, transaction

KINDS = ("偏好", "脈絡", "事實")
MAX_CONTENT = 500


def _version(c, mid, change, by):
    r = c.execute("SELECT * FROM memory_items WHERE id=?", (mid,)).fetchone()
    no = (c.execute("SELECT MAX(version_no) FROM memory_versions WHERE memory_id=?", (mid,)).fetchone()[0] or 0) + 1
    c.execute("INSERT INTO memory_versions (memory_id, version_no, content, status, change, changed_by, created_at) VALUES (?,?,?,?,?,?,?)",
              (mid, no, r["content"], r["status"], change, by, db.now()))


def add(content, kind="脈絡", project_id=None, source="組長輸入", source_ref=None, by="組長", *, connection=None):
    content = (content or "").strip()
    if not content:
        raise RuleViolation("記憶內容不能空白。")
    if len(content) > MAX_CONTENT:
        raise RuleViolation(f"記憶內容最多 {MAX_CONTENT} 字。")
    if kind not in KINDS:
        raise RuleViolation(f"記憶種類只能是：{'、'.join(KINDS)}")
    if project_id is not None and not db.get_project(project_id):
        raise RuleViolation("找不到這個專題。")
    with transaction(conn=connection) as c:
        dup = c.execute("SELECT id FROM memory_items WHERE content=? AND project_id IS ? AND status='有效'", (content, project_id)).fetchone()
        if dup:
            return dup["id"]
        mid = c.execute("INSERT INTO memory_items (scope, project_id, kind, content, source, source_ref, created_by, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", ("專題" if project_id else "全域", project_id, kind, content, source, source_ref,
                                                        by, db.now(), db.now())).lastrowid
        _version(c, mid, "建立", by)
    return mid


def save_writing(values, project_id=None, message=None):
    """An explicit user request. All items succeed together or none are saved."""
    if not values or len(values)>12 or any(not v.strip() for v in values):
        raise RuleViolation("一次請明確列出 1 至 12 項寫作偏好。")
    result = []
    with transaction() as c:
        for v in dict.fromkeys(values):
            content = "寫作偏好："+v.strip()
            mid = add(content, "偏好", project_id, "對話" if message else "組長輸入",
                      f"message:{message}" if message else None, connection=c)
            if not c.execute("SELECT 1 FROM memory_items WHERE id=? AND kind='偏好' AND status='有效' "
                             "AND project_id IS ? AND content=?", (mid, project_id, content)).fetchone():
                raise RuleViolation("相同文字已有不同類型的記憶，請核對後再儲存。")
            result.append(mid)
    return result


def update(mid, content, rev, by="組長"):
    content = (content or "").strip()
    if not content or len(content) > MAX_CONTENT:
        raise RuleViolation(f"記憶內容要有 1 到 {MAX_CONTENT} 字。")
    with transaction() as c:
        cur = c.execute("UPDATE memory_items SET content=?, updated_at=?, rev=rev+1 WHERE id=? AND rev=?", (content, db.now(), mid, rev))
        if cur.rowcount != 1:
            if not c.execute("SELECT 1 FROM memory_items WHERE id=?", (mid,)).fetchone():
                raise RuleViolation("找不到這筆記憶。")
            raise StaleWrite("這筆記憶在你讀取之後已經被改過，請重新載入。")
        _version(c, mid, "修改", by)
    return get(mid)


def set_status(mid, active, by="組長"):
    with transaction() as c:
        r = c.execute("SELECT status FROM memory_items WHERE id=?", (mid,)).fetchone()
        if not r:
            raise RuleViolation("找不到這筆記憶。")
        new = "有效" if active else "停用"
        if r["status"] != new:
            c.execute("UPDATE memory_items SET status=?, updated_at=?, rev=rev+1 WHERE id=?", (new, db.now(), mid))
            _version(c, mid, "恢復" if active else "停用", by)
    return get(mid)


def get(mid):
    r = db.query("SELECT * FROM memory_items WHERE id=?", (mid,))
    if not r:
        return None
    r = dict(r[0])
    r["versions"] = [dict(v) for v in db.query("SELECT version_no, content, status, change, changed_by, created_at FROM memory_versions"
                                               " WHERE memory_id=? ORDER BY version_no", (mid,))]
    return r


def items(project_id=None, include_inactive=False):
    sql = "SELECT * FROM memory_items WHERE (project_id IS NULL" + (" OR project_id=?)" if project_id else ")")
    args = (project_id,) if project_id else ()
    if not include_inactive:
        sql += " AND status='有效'"
    return [dict(r) for r in db.query(sql + " ORDER BY scope, id", args)]


def context_text(project_id=None, limit=20):
    """給對話情境用：有效的記憶，標示範圍與種類。"""
    rows = items(project_id)[:limit]
    if not rows:
        return ""
    return "\n".join(f"- （{r['scope']}／{r['kind']}）{r['content']}" for r in rows)


# ---------- 偏好 ----------
PREFS = {
    "chat.reply_length": {"label": "對話回覆長度", "choices": ["簡短", "一般", "詳細"], "default": "一般"},
    "ui.density": {"label": "畫面密度", "choices": ["標準", "緊湊"], "default": "標準"},
    "notify.channels": {"label": "通知管道", "multi": ["網頁", "LINE"], "default": ["網頁"]},
    "notify.quiet_hours": {"label": "勿擾時段", "time_range": True, "default": None},
    "review.auto_program_checks": {"label": "送審時自動程式核驗", "bool": True, "default": True},
}


def _check_pref(key, value):
    spec = PREFS.get(key)
    if not spec:
        raise RuleViolation(f"沒有這個偏好設定：{key}")
    if "choices" in spec and value not in spec["choices"]:
        raise RuleViolation(f"「{spec['label']}」只能是：{'、'.join(spec['choices'])}")
    if "multi" in spec and (not isinstance(value, list) or not value or any(v not in spec["multi"] for v in value)):
        raise RuleViolation(f"「{spec['label']}」要從 {'、'.join(spec['multi'])} 選至少一個。")
    if spec.get("bool") and not isinstance(value, bool):
        raise RuleViolation(f"「{spec['label']}」只能是開或關。")
    if spec.get("time_range") and value is not None:
        import re
        if not (isinstance(value, dict) and all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value.get(k) or "")) for k in ("start", "end"))):
            raise RuleViolation("勿擾時段格式是 {start: \"23:00\", end: \"07:00\"}，或設為不使用。")


def preferences():
    stored = {r["key"]: r for r in db.query("SELECT * FROM preferences")}
    out = []
    for k, spec in PREFS.items():
        r = stored.get(k)
        out.append({"key": k, "label": spec["label"], "value": json.loads(r["value"]) if r else spec["default"], "default": spec["default"],
                    "options": spec.get("choices") or spec.get("multi"), "rev": r["rev"] if r else 0,
                    "updated_at": r["updated_at"] if r else None})
    return {"preferences": out}


def set_preference(key, value, rev=None, by="組長"):
    _check_pref(key, value)
    if key == "notify.channels" and "LINE" in value:
        from core import integrations
        if integrations.mode("LINE") != "已授權":
            raise RuleViolation("LINE 還沒有授權，不能設為通知管道。請先在平台工具完成授權。")
    with transaction() as c:
        old = c.execute("SELECT value, rev FROM preferences WHERE key=?", (key,)).fetchone()
        if rev is not None and (old["rev"] if old else 0) != rev:
            raise StaleWrite("這個設定在你讀取之後已經被改過，請重新載入。")
        new = json.dumps(value, ensure_ascii=False)
        if old:
            c.execute("UPDATE preferences SET value=?, updated_by=?, updated_at=?, rev=rev+1 WHERE key=?", (new, by, db.now(), key))
        else:
            c.execute("INSERT INTO preferences (key, value, updated_by, updated_at, rev) VALUES (?,?,?,?,1)", (key, new, by, db.now()))
        c.execute("INSERT INTO preference_history (key, old_value, new_value, changed_by, changed_at) VALUES (?,?,?,?,?)",
                  (key, old["value"] if old else None, new, by, db.now()))
    return preferences()


PREF_SCOPE = "個人偏好（所有專題共用）"


def preference_history(key=None, cursor=None, limit=20):
    """偏好的完整異動歷史（跨工作階段），新的在前。cursor 是上一頁回傳的 next_cursor（o:位移）。
    偏好只有選項、開關與時段，沒有秘密，所以前後的值都可以顯示。"""
    if key is not None and key not in PREFS:
        raise RuleViolation(f"沒有這個偏好設定：{key}")
    offset = int(cursor[2:]) if cursor else 0
    where, args = ("WHERE key=?", [key]) if key else ("", [])
    rows = db.query(f"SELECT h.*, (SELECT COUNT(*) FROM preference_history x WHERE x.key=h.key AND x.id<=h.id) AS version"
                    f" FROM preference_history h {where} ORDER BY h.id DESC LIMIT ? OFFSET ?", tuple(args + [limit + 1, offset]))
    total = db.query(f"SELECT COUNT(*) AS n FROM preference_history {where}", tuple(args))[0]["n"]
    more = len(rows) > limit
    items = [{"id": r["id"], "key": r["key"], "label": PREFS.get(r["key"], {}).get("label", r["key"]), "version": r["version"],
              "scope": PREF_SCOPE, "changed_at": r["changed_at"], "changed_by": r["changed_by"],
              "old_value": json.loads(r["old_value"]) if r["old_value"] is not None else PREFS.get(r["key"], {}).get("default"),
              "old_was_default": r["old_value"] is None,
              "new_value": json.loads(r["new_value"])} for r in rows[:limit]]
    return {"items": items, "total": total, "next_cursor": f"o:{offset + limit}" if more else None, "limit": limit}


def preference(key):
    r = db.query("SELECT value FROM preferences WHERE key=?", (key,))
    return json.loads(r[0]["value"]) if r else PREFS[key]["default"]
