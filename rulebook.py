"""規則管理：寫作規則與審核規則。

規則分三層，越具體的越優先：
- 專題規則：只用在這個專題
- 老師規則：這位老師的每門課都用（依專題的「授課老師」判斷）
- 個人規則：組長自己的習慣，所有課都用

每條規則另外標「適用形式」：全部、書面報告、簡報、程式。
程式依檔案類型或任務類型自動挑出適用的規則，不用組長每門課設定。

優先順序：老師的作業要求文件 > 專題規則 > 老師規則 > 個人規則 > Agent 預設。
作業要求文件不是規則，Skill 會要求模型以作業要求為準。
"""
import json
from pathlib import Path

import db

LAYERS = ["專題", "老師", "個人"]  # 由高到低
FORMS = ["全部", "書面報告", "簡報", "程式"]
KINDS = ["寫作", "審核"]
ORIGINS = ["手動", "範例報告", "修改比對", "老師回饋", "審核標記"]

FILE_FORM = {".docx": "書面報告", ".md": "書面報告", ".txt": "書面報告", ".pdf": "書面報告",
             ".pptx": "簡報", ".ipynb": "程式", ".py": "程式"}
TASK_FORM = {"文件撰寫": "書面報告", "文獻整理": "書面報告", "簡報製作": "簡報",
             "數據分析": "程式", "模型訓練": "程式", "系統開發": "程式"}


def form_of_file(filename):
    return FILE_FORM.get(Path(filename or "").suffix.lower())


def form_of_task(task_type):
    return TASK_FORM.get(task_type or "")


# ---------- 存取 ----------
def add_rule(content, layer, form, kind="寫作", pid=None, origin="手動", status="建議",
             example="", example_src="", reason="", conflicts=(), *, connection=None):
    """新增一條規則。老師規則記老師姓名，專題規則記專題編號，用來判斷適用範圍。"""
    p = db.get_project(pid) if pid else None
    scope = (p["teacher"] or "") if layer == "老師" and p else (str(pid) if layer == "專題" and pid else "")
    from core import rule_history
    from core.tx import transaction
    with transaction(conn=connection) as c:  # 規則與版本紀錄同一個交易（D4）
        rid = c.execute(
            "INSERT INTO rules (content, layer, strength, scope_value, source, confirmed_by, created_at, kind, form, status,"
            " example, example_src, reason, origin, conflicts, project_id, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (content.strip(), layer, "偏好", scope, origin, "組長" if status == "採用" else None, db.now(), kind,
             form if form in FORMS else "全部", status, example, example_src, reason, origin,
             json.dumps(list(conflicts)), pid, db.now())).lastrowid
        rule_history.record(c, rid, "建立", "組長" if origin == "手動" else origin)
    if status == "採用" and connection is not None:
        connection.execute("INSERT INTO logs(project_id,ts,actor,action,basis,result) VALUES (?,?,?,?,?,?)",
                           (pid,db.now(),"組長","新增規則",f"{layer}／{form}／{kind}",content[:80]))
    elif status == "採用":
        db.log(pid, "組長", "新增規則", basis=f"{layer}／{form}／{kind}", result=content[:80])
    return rid


def get_rule(rid):
    rows = db.query("SELECT * FROM rules WHERE id=?", (rid,))
    return rows[0] if rows else None


def update_rule(rid, pid=None, **fields):
    """組長修改規則（層、形式、內容、狀態）。改成老師或專題規則時，重新記錄適用範圍。"""
    r = get_rule(rid)
    if not r:
        return
    if "layer" in fields:
        p = db.get_project(pid or r["project_id"]) if (pid or r["project_id"]) else None
        layer = fields["layer"]
        fields["scope_value"] = ((p["teacher"] or "") if layer == "老師" and p else
                                 str(p["id"]) if layer == "專題" and p else "")
    if fields.get("status") == "採用":
        fields["confirmed_by"] = "組長"
    fields["updated_at"] = db.now()
    cols = ", ".join(f"{k}=?" for k in fields)
    from core import rule_history
    from core.tx import transaction
    with transaction() as c:  # 規則與版本紀錄同一個交易（D4）
        c.execute(f"UPDATE rules SET {cols} WHERE id=?", (*fields.values(), rid))
        rule_history.record(c, rid, "修改", "組長")
    changed = {k: v for k, v in fields.items() if k in ("layer", "form", "content", "status") and r.get(k) != v}
    if changed:
        action = {"採用": "採用規則", "不採用": "不採用規則"}.get(changed.get("status"), "修改規則")
        db.log(pid or r["project_id"], "組長", action, basis=f"R{rid}",
               result="、".join(f"{k}：{r.get(k)} → {v}" for k, v in changed.items() if k != "status") or r["content"][:80])


def delete_rule(rid, pid=None):
    r = get_rule(rid)
    if r:
        from core import rule_history
        from core.tx import transaction
        with transaction() as c:  # 刪除也留紀錄，可以用回滾還原（D4）
            c.execute("DELETE FROM rules WHERE id=?", (rid,))
            rule_history.record(c, rid, "刪除", "組長")
        db.log(pid or r["project_id"], "組長", "刪除規則", basis=f"R{rid}", result=r["content"][:80])


def teacher_rules(teacher):
    if not teacher:
        return []
    return db.query("SELECT * FROM rules WHERE layer='老師' AND scope_value=? ORDER BY id", (teacher,))


def in_scope(r, p):
    """這條規則的範圍有沒有包含這個專題。"""
    if r["layer"] == "個人":
        return True
    if r["layer"] == "老師":
        from core.rule_scope import matches
        return matches(r["scope_value"],p)
    return r["scope_value"] == str(p["id"])


def project_rules(pid, status=None, kind=None):
    """和這個專題有關的規則：範圍包含這個專題的，加上在這個專題提出、還在等確認的建議。"""
    p = db.get_project(pid)
    rows = db.query("SELECT * FROM rules ORDER BY id")
    out = [r for r in rows if in_scope(r, p) or (r["status"] == "建議" and r["project_id"] == pid)]
    if status:
        out = [r for r in out if r["status"] == status]
    if kind:
        out = [r for r in out if (r["kind"] or "寫作") == kind]
    return out


def off_ids(pid):
    """組長在這個專題關掉的規則（例如老師規則不適用這門課）。"""
    return set(json.loads(db.get_meta(f"rules_off:{pid}", "[]")))


def set_off(pid, rid, off):
    ids = off_ids(pid)
    ids = ids | {rid} if off else ids - {rid}
    db.set_meta(f"rules_off:{pid}", json.dumps(sorted(ids)))
    r = get_rule(rid)
    db.log(pid, "組長", "這個專題不用這條規則" if off else "這個專題恢復使用規則", basis=f"R{rid}",
           result=(r or {}).get("content", "")[:80])


def conflicts_of(r):
    try:
        return set(json.loads(r.get("conflicts") or "[]"))
    except (json.JSONDecodeError, TypeError):
        return set()


def set_conflict(a, b, on=True):
    from core import rule_history
    from core.tx import transaction
    with transaction() as conn:
        for x, y in ((a, b), (b, a)):
            r = get_rule(x)
            if r:
                c = conflicts_of(r)
                c = c | {y} if on else c - {y}
                conn.execute("UPDATE rules SET conflicts=? WHERE id=?", (json.dumps(sorted(c)), x))
                rule_history.record(conn, x, "修改", "組長")


def _rank(r):
    return (LAYERS.index(r["layer"]) if r["layer"] in LAYERS else 9, -r["id"])  # 同一層時，比較新的優先


def applicable(pid, form=None, kind="寫作"):
    """這個專題、這種形式要用的規則。回傳 (要用的規則, 被蓋掉的 [(被蓋掉的, 蓋掉它的)])。
    form 為 None 代表不限形式（例如不知道檔案類型時），只排除明確標成其他形式的規則以外都用。"""
    off = off_ids(pid)
    rules = [r for r in project_rules(pid, status="採用", kind=kind)
             if r["id"] not in off and ((r["form"] or "全部") in ("全部", form) or
                  (form is None and not (r["scope_value"] or "").startswith("scope:v1:")))]
    rules.sort(key=_rank)
    keep, overridden = [], []
    for r in rules:
        winner = next((k for k in keep if k["id"] in conflicts_of(r) or r["id"] in conflicts_of(k)), None)
        if winner:
            overridden.append((r, winner))
        else:
            keep.append(r)
    keep.sort(key=lambda r: r["id"])
    return keep, overridden


def label(r):
    return f"R{r['id']}【{r['layer']}規則／{r['form'] or '全部'}】"


def rules_text(rules, with_example=True):
    """送給模型的規則清單。"""
    lines = []
    for r in rules:
        line = f"{label(r)}{r['content']}"
        if with_example and r.get("example"):
            line += f"（例：「{r['example'][:60]}」）"
        lines.append(line)
    return "\n".join(lines)


def overridden_note(overridden):
    return [f"{label(r)}{r['content']}　被 {label(w)}{w['content']} 蓋掉（{w['layer']}規則優先）" for r, w in overridden]
