"""寫作規則的版本與回滾（D4，M5-8）。

- 規則每次建立、修改、刪除，都在同一個交易裡留一份快照（rule_versions，只能新增）
- 回滾是把規則改回某一版的內容（被刪掉的規則會用原本的編號還原），回滾本身也是一筆新版本，舊紀錄不刪
- 回滾會改變之後審核與潤飾用的規則，所以走統一確認（rule.rollback）
- 第 4 版升級時，既有的規則各記一筆「既有」版本，作為回滾的起點
"""
import json

import db
from core.tx import RuleViolation, StaleWrite, transaction

FIELDS = ("content", "layer", "strength", "scope_value", "source", "confirmed_by", "created_at", "kind", "form", "status",
          "example", "example_src", "reason", "origin", "conflicts", "project_id", "updated_at")


def _cols(c):
    return [r[1] for r in c.execute("PRAGMA table_info(rules)").fetchall()]


def record(c, rule_id, change, by, rollback_to=None):
    """在呼叫端的交易裡記下規則目前的樣子。"""
    row = c.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
    snap = None if change == "刪除" else json.dumps(dict(row), ensure_ascii=False)
    if change != "刪除" and row is None:
        raise RuleViolation("找不到這條規則。")
    no = (c.execute("SELECT MAX(version_no) FROM rule_versions WHERE rule_id=?", (rule_id,)).fetchone()[0] or 0) + 1
    return c.execute("INSERT INTO rule_versions (rule_id, version_no, snapshot, change, changed_by, rollback_to, created_at)"
                     " VALUES (?,?,?,?,?,?,?)", (rule_id, no, snap, change, by, rollback_to, db.now())).lastrowid


def history(rule_id):
    from core.rule_scope import decode
    rows = db.query("SELECT * FROM rule_versions WHERE rule_id=? ORDER BY version_no", (rule_id,))
    out = []
    for r in rows:
        s = json.loads(r["snapshot"]) if r["snapshot"] else None
        out.append({"version_id": r["id"], "version_no": r["version_no"], "change": r["change"], "changed_by": r["changed_by"],
                    "created_at": r["created_at"], "rollback_to": r["rollback_to"],
                    "scope": decode(s["scope_value"]) if s else None,
                    "source": s.get("source") if s else None, "project_id": s.get("project_id") if s else None,
                    "content": s["content"] if s else None, "status": s["status"] if s else None,
                    "layer": s["layer"] if s else None, "form": s.get("form") if s else None})
    cur = db.query("SELECT id FROM rules WHERE id=?", (rule_id,))
    return {"rule_id": rule_id, "exists": bool(cur), "versions": out}


def request_rollback(rule_id, version_no, by="組長", source_entry="任務頁"):
    v = db.query("SELECT * FROM rule_versions WHERE rule_id=? AND version_no=?", (rule_id, version_no))
    if not v:
        raise RuleViolation("找不到這個規則版本。")
    v = v[0]
    if v["snapshot"] is None:
        raise RuleViolation("這一版是刪除紀錄，不能回滾到刪除。要刪除規則請直接刪除。")
    latest = db.query("SELECT MAX(version_no) AS n FROM rule_versions WHERE rule_id=?", (rule_id,))[0]["n"]
    if latest == version_no:
        raise RuleViolation("這已經是目前的版本。")
    snap = json.loads(v["snapshot"])
    pid = snap.get("project_id")
    from core import confirmations
    return confirmations.request("rule.rollback", f"把規則 R{rule_id} 回到第 {version_no} 版：{snap['content'][:40]}",
                                 {"rule_id": rule_id, "version_id": v["id"], "version_no": version_no, "latest": latest},
                                 project_id=pid, source_entry=source_entry,
                                 impact=["之後的審核與潤飾會用回滾後的規則", "已經完成的審核不會重算", "回滾會留下新的版本紀錄"])


def _check(p):
    latest = db.query("SELECT MAX(version_no) AS n FROM rule_versions WHERE rule_id=?", (p["rule_id"],))[0]["n"]
    if latest != p["latest"]:
        raise StaleWrite("確認之後這條規則又有變動，請重新產生回滾確認。")


def _exec(p, by):
    v = db.query("SELECT snapshot FROM rule_versions WHERE id=?", (p["version_id"],))[0]
    snap = json.loads(v["snapshot"])
    from core import confirmations
    with transaction() as c:
        confirmations.guard(c)  # 確認自己還持有執行權，不會和對帳重複回滾
        if c.execute("SELECT MAX(version_no) FROM rule_versions WHERE rule_id=?",(p["rule_id"],)).fetchone()[0]!=p["latest"]:
            raise StaleWrite("規則已有新版，請重新確認。")
        cols = [k for k in _cols(c) if k != "id" and k in snap]
        if c.execute("SELECT 1 FROM rules WHERE id=?", (p["rule_id"],)).fetchone():
            c.execute(f"UPDATE rules SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?",
                      (*[snap[k] for k in cols], p["rule_id"]))
        else:
            c.execute(f"INSERT INTO rules (id, {', '.join(cols)}) VALUES (?, {', '.join('?' for _ in cols)})",
                      (p["rule_id"], *[snap[k] for k in cols]))
        c.execute("UPDATE rules SET updated_at=? WHERE id=?", (db.now(), p["rule_id"]))
        vid = record(c, p["rule_id"], "回滾", by, rollback_to=p["version_id"])
    db.log(snap.get("project_id"), by, "回滾規則", basis=f"R{p['rule_id']}", result=f"回到第 {p['version_no']} 版")
    return {"rule_id": p["rule_id"], "rule_version_id": vid}


def _register():
    from core import confirmations
    confirmations.register("rule.rollback", label="回滾寫作規則", check=_check, execute=_exec,
                           done=lambda p, r: bool(db.query("SELECT 1 FROM rule_versions WHERE rule_id=? AND rollback_to=?"
                                                           " AND created_at >= ?", (p["rule_id"], p["version_id"], r["decided_at"]))),
                           alternatives=["直接修改規則內容", "針對這個專題關閉這條規則"])


_register()
