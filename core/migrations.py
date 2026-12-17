"""資料庫版本與遷移。

- 版本記在 schema_migrations（加上 PRAGMA user_version 方便快速判斷）。
- 全新的資料庫直接建到最新版。
- 已經有資料的舊資料庫不會自動升級：程式會停下來請組長先用 tools/migrate.py 試跑、看過報告再決定。
- 遷移在單一交易裡完成，任何一步失敗整批取消，資料庫維持原狀。
"""
import hashlib
import json
import re
import sqlite3
from datetime import datetime

from core import paths, schema_check
from core import schema_v1 as v1
from core import schema_v2 as v2
from core import schema_v3 as v3
from core import schema_v4 as v4
from core import schema_v5 as v5
from core import schema_v6 as v6
from core import schema_v7 as v7
from core import schema_v8 as v8

LATEST = 8
APP_ID = 0x544C4131  # PRAGMA application_id：組長小助理的資料庫（"TLA1"，各版本共用，版本看 user_version）


class SchemaMismatch(Exception):
    """資料庫版本和這一版程式不相容。"""


class NeedsMigration(SchemaMismatch):
    pass


class NewerSchema(SchemaMismatch):
    pass


class IncompatibleSchema(SchemaMismatch):
    pass


class Blocked(Exception):
    """遷移前檢查沒有通過，不能開始。"""


def _fingerprint(text):
    text = re.sub(r"--[^\n]*", "", text)      # 註解與空白不影響結構，改說明文字不會讓資料庫變成不相容
    text = re.sub(r"\s+", " ", text).strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _v1_text():
    import db
    return "\n".join([db.SCHEMA, repr(db.NEW_COLUMNS), repr(v1.ADD_COLUMNS), v1.NEW_TABLES, v1.UID_TRIGGERS,
                      v1.OLD_TABLE_INDEXES, v1.APPEND_ONLY_TRIGGERS, v1.GUARD_MESSAGE, str(v1.MIN_WRITER), str(APP_ID)])


def schema_checksum(version=None):
    """某一版程式定義的結構指紋（預設是最新版）。資料庫記錄的指紋不同，代表是別的結構，不能直接使用。
    第 1 版的計算方式與 C1、D1 相同，舊的測試副本仍然認得。"""
    version = LATEST if version is None else version
    if version == 1:
        return _fingerprint(_v1_text())
    parts = [_v1_text(), repr(v2.ADD_COLUMNS), v2.NEW_TABLES, v2.APPEND_ONLY_TRIGGERS, str(v2.MIN_WRITER)]
    if version >= 3:
        parts += [v3.NEW_TABLES, repr(v3.ADD_COLUMNS), str(v3.MIN_WRITER)]
    if version >= 4:
        parts += [v4.NEW_TABLES, repr(v4.ADD_COLUMNS), v4.APPEND_ONLY_TRIGGERS, str(v4.MIN_WRITER)]
    if version >= 5:
        parts += [v5.NEW_TABLES, repr(v5.ADD_COLUMNS), v5.APPEND_ONLY_TRIGGERS, str(v5.MIN_WRITER)]
    if version >= 6:
        parts += [v6.NEW_TABLES, repr(v6.ADD_COLUMNS), v6.APPEND_ONLY_TRIGGERS, str(v6.MIN_WRITER)]
    if version >= 7:
        parts += [v7.NEW_TABLES, repr(v7.ADD_COLUMNS), v7.APPEND_ONLY_TRIGGERS, str(v7.MIN_WRITER)]
    if version >= 8:
        parts += [v8.NEW_TABLES, repr(v8.ADD_COLUMNS), v8.APPEND_ONLY_TRIGGERS, str(v8.MIN_WRITER)]
    return _fingerprint("\n".join(parts))


NEEDS_MIGRATION_TEXT = ("資料庫是舊版（第 {v} 版），這一版程式需要第 {latest} 版。為了不在開啟時默默修改你的資料，程式不會自動升級。"
                        "請先執行 python tools\\migrate.py 試跑並查看報告，確認沒問題再加 --apply 正式升級（會先自動備份）。")


def require_compatible(conn):
    """每次開連線都檢查：版本、識別碼、結構指紋都要和這一版程式相同。"""
    uv = conn.execute("PRAGMA user_version").fetchone()[0]
    aid = conn.execute("PRAGMA application_id").fetchone()[0]
    if aid == 0 and uv == 0:
        raise NeedsMigration(NEEDS_MIGRATION_TEXT.format(v=0, latest=LATEST))
    if aid != APP_ID:
        raise IncompatibleSchema("這個資料庫的結構和這一版程式不相容（可能是開發中的試用版 step5_B 升級過的測試副本）。"
                                 "請不要使用它：刪掉這份副本，重新從正式資料複製一份再升級。")
    if uv > LATEST:
        raise NewerSchema("資料庫是比這一版程式更新的版本，請改用較新的程式，不要用舊程式開啟。")
    if uv < LATEST:
        raise NeedsMigration(NEEDS_MIGRATION_TEXT.format(v=uv, latest=LATEST))
    row = conn.execute("SELECT checksum FROM schema_migrations WHERE version=?", (LATEST,)).fetchone()
    if not row or row[0] != schema_checksum(LATEST):
        raise IncompatibleSchema("資料庫的結構指紋和這一版程式不同，可能是別的版本建立的。為了安全，程式不會使用它。")


_EXPECTED = {}


def expected_schema(version):
    """依目前程式碼在記憶體建一份空資料庫，回傳某一版的結構描述。version=0 是舊版程式的結構。"""
    if version not in _EXPECTED:
        from core import tx
        conn = tx.open_conn(":memory:", check_version=False)
        try:
            if version == 0:
                conn.execute("BEGIN")
                legacy_complete(conn)
                conn.execute("COMMIT")
            else:
                apply_all(conn, None, target=version)
            _EXPECTED[version] = schema_check.describe(conn)
        finally:
            conn.close()
    return _EXPECTED[version]


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def run_script(conn, sql):
    """逐條執行 SQL。不用 executescript，因為它會自動提交，破壞「整批成功才寫入」。"""
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt and not all(x.strip().startswith("--") or not x.strip() for x in stmt.splitlines()):
                conn.execute(stmt)
            buf = ""
    if buf.strip() and not all(x.strip().startswith("--") or not x.strip() for x in buf.splitlines()):
        raise ValueError("SQL 沒有完整結束：" + buf[:80])


def user_tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def current_version(conn):
    if "schema_migrations" in user_tables(conn):
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        return row[0] or 0
    return 0


def columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def counts(conn):
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sorted(user_tables(conn))}


# ---------- 第 0 版補齊：舊版 init_db 做的事 ----------
def legacy_complete(conn):
    """把舊資料庫補到舊版程式的最後狀態（缺的表、缺的欄位、舊的資料搬移），和舊版 init_db 相同。"""
    import db
    run_script(conn, db.SCHEMA)
    added = set()
    for table, cols in db.NEW_COLUMNS.items():
        have = columns(conn, table)
        for col, typ in cols:
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                added.add((table, col))
    if ("stages", "group_no") in added:
        conn.execute("UPDATE stages SET group_no=(SELECT group_no FROM projects WHERE projects.id=stages.project_id)"
                     " WHERE stage='期中'")
    if ("stages", "topic") in added:
        conn.execute("UPDATE stages SET topic=(SELECT topic FROM projects p WHERE p.id=stages.project_id)"
                     " WHERE (SELECT COALESCE(p.continues, 1) FROM projects p WHERE p.id=stages.project_id)=1"
                     " OR stage=(SELECT p.current_stage FROM projects p WHERE p.id=stages.project_id)")


# ---------- 遷移前檢查 ----------
def precheck(conn):
    """回傳 (擋住遷移的問題, 提醒)。擋住的問題要先在舊版程式處理，不會自動修。"""
    blocking, notes = [], []
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        blocking.append("資料庫完整性檢查沒有通過")
    tables = user_tables(conn)
    if "projects" in tables and "topic" not in columns(conn, "projects"):
        blocking.append("資料庫是非常早期的版本（沒有題目欄位），請先用舊版程式開啟一次")
    for t in v1.LEGACY_UNUSED:
        if t in tables and conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]:
            blocking.append(f"舊表 {t} 有資料，預期是空的，為了不弄丟資料先停止")
    if "tasks" in tables and "code" in columns(conn, "tasks"):
        dup = conn.execute("SELECT project_id, stage, code, COUNT(*) FROM tasks WHERE code IS NOT NULL"
                           " GROUP BY project_id, stage, code HAVING COUNT(*) > 1").fetchall()
        for d in dup:
            blocking.append(f"專題 {d[0]} {d[1]} 的任務編號 {d[2]} 重複 {d[3]} 次")
    orphans = conn.execute("PRAGMA foreign_key_check").fetchall()
    if orphans:
        by = {}
        for o in orphans:
            by[o[0]] = by.get(o[0], 0) + 1
        blocking.append("有對不到上層資料的紀錄（外鍵孤兒）：" + "、".join(f"{t} {n} 筆" for t, n in sorted(by.items()))
                        + "。為了不在不一致的資料上升級，先停止")
    return blocking, notes


# ---------- 第 1 版 ----------
G_CODE = re.compile(r"^[Gg](\d+)$")
T_CODE = re.compile(r"^[Tt](\d+)$")
BULLET = re.compile(r"^\s*(?:[-*•・‧]|\d+[.)、]|[（(]\d+[）)])\s*")


def split_refs(text):
    return [x for x in re.split(r"[、,，\s]+", text or "") if x]


def split_criteria(text):
    out = []
    for line in (text or "").splitlines():
        s = BULLET.sub("", line).strip()
        if s:
            out.append(s)
    return out


def migrate_1(conn, data_dir):
    """回傳報告（只有筆數、編號與原因，不含姓名或文件內容）。"""
    ts = now()
    blocking, notes = precheck(conn)
    if blocking:
        raise Blocked("\n".join(blocking))
    legacy_complete(conn)
    # 補齊後的結構必須和舊版程式完全相同（含索引、CHECK、觸發器），有不認得的表、欄位或規則就停止
    diffs = schema_check.compare(expected_schema(0), schema_check.describe(conn))
    if diffs:
        raise Blocked("資料庫結構和舊版程式預期的不同，為了不弄錯資料先停止：" + "、".join(diffs[:10]))
    for t in v1.LEGACY_REBUILT:  # 確認過是空的
        conn.execute(f"DROP TABLE IF EXISTS {t}")
    for table, col, typ in v1.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    for t in v1.UID_TABLES:
        conn.execute(f"UPDATE {t} SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL")
    run_script(conn, v1.NEW_TABLES)
    run_script(conn, v1.UID_TRIGGERS)
    run_script(conn, v1.OLD_TABLE_INDEXES)
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (1, ?, ?, ?)",
                 ("批次B：穩定編號、版本、正式驗收、進度基準、相對路徑", ts, schema_checksum(1)))
    issues = []

    def issue(table, row_id, kind, detail):
        issues.append((table, row_id, kind))
        conn.execute("INSERT INTO migration_issues (migration_version, table_name, row_id, kind, detail, created_at)"
                     " VALUES (1,?,?,?,?,?)", (table, row_id, kind, detail, ts))

    # 階段順序：期中、期末在前，其他自訂階段依建立順序
    for pid, in conn.execute("SELECT DISTINCT project_id FROM stages").fetchall():
        rows = conn.execute("SELECT id, stage FROM stages WHERE project_id=? ORDER BY"
                            " CASE stage WHEN '期中' THEN 1 WHEN '期末' THEN 2 ELSE 3 END, id", (pid,)).fetchall()
        for i, r in enumerate(rows, 1):
            conn.execute("UPDATE stages SET position=? WHERE id=?", (i, r[0]))

    stage_keys = conn.execute("SELECT DISTINCT project_id, stage FROM goals UNION SELECT DISTINCT project_id, stage FROM tasks").fetchall()
    import db
    task_fields = db.TASK_FIELDS
    for pid, stage in stage_keys:
        goals = conn.execute("SELECT * FROM goals WHERE project_id=? AND stage=? ORDER BY id", (pid, stage)).fetchall()
        for i, g in enumerate(goals, 1):
            conn.execute("UPDATE goals SET position=?, version_no=1 WHERE id=?", (i, g["id"]))
            conn.execute("INSERT INTO goal_versions (goal_id, version_no, item, criteria, source, basis, status, changed_by, reason,"
                         " created_at) VALUES (?,1,?,?,?,?,?,'舊資料','遷移時的內容',?)",
                         (g["id"], g["item"], g["criteria"], g["source"], g["basis"], g["status"], ts))
        tasks = conn.execute("SELECT * FROM tasks WHERE project_id=? AND stage=?", (pid, stage)).fetchall()
        tasks = sorted(tasks, key=lambda t: (int(t["code"][1:]) if (t["code"] or "")[1:].isdigit() else 9999, t["id"]))
        by_code = {t["code"]: t["id"] for t in tasks if t["code"]}
        linked_any, crit_any = False, False
        for i, t in enumerate(tasks, 1):
            conn.execute("UPDATE tasks SET position=?, version_no=1 WHERE id=?", (i, t["id"]))
            data = {f: t[f] for f in task_fields if f in t.keys()}
            conn.execute("INSERT INTO task_versions (task_id, version_no, data, changed_by, reason, created_at)"
                         " VALUES (?,1,?,'舊資料','遷移時的內容',?)", (t["id"], json.dumps(data, ensure_ascii=False), ts))
            for ref in dict.fromkeys(split_refs(t["goal_refs"])):
                m = G_CODE.match(ref)
                if m and 1 <= int(m.group(1)) <= len(goals):
                    conn.execute("INSERT OR IGNORE INTO task_goal_links (task_id, goal_id, origin, confirmed, created_at)"
                                 " VALUES (?,?,'舊資料',0,?)", (t["id"], goals[int(m.group(1)) - 1]["id"], ts))
                    linked_any = True
                else:
                    issue("tasks", t["id"], "對應目標編號無法對應",
                          f"任務 {t['code'] or t['id']} 寫的目標編號「{ref}」在這個階段找不到，沒有建立對應")
            for ref in dict.fromkeys(split_refs(t["depends_on"])):
                dep = by_code.get(ref) if T_CODE.match(ref) else None
                if dep and dep != t["id"]:
                    conn.execute("INSERT OR IGNORE INTO task_dependencies (task_id, depends_on_id, created_at) VALUES (?,?,?)",
                                 (t["id"], dep, ts))
                else:
                    issue("tasks", t["id"], "前置任務無法對應",
                          f"任務 {t['code'] or t['id']} 的前置任務「{ref}」在這個階段找不到，沒有建立依賴")
            for j, c in enumerate(split_criteria(t["criteria"]), 1):
                conn.execute("INSERT INTO acceptance_criteria (task_id, position, content, strength, source, created_at)"
                             " VALUES (?,?,?,'待確認','舊資料',?)", (t["id"], j, c, ts))
                crit_any = True
        sid = conn.execute("SELECT id FROM stages WHERE project_id=? AND stage=?", (pid, stage)).fetchone()
        ref_id = sid[0] if sid else None
        if linked_any:
            issue("stages", ref_id, "目標對應待確認",
                  f"專題 {pid} {stage}：任務對應的目標原本用清單位置（G3 = 第 3 個）記錄，已依目前程式的解讀轉成編號。"
                  "如果目標在分工後曾重新產生，舊編號可能指錯，請逐項確認")
        if crit_any:
            issue("stages", ref_id, "驗收標準強度待確認",
                  f"專題 {pid} {stage}：任務的完成標準已拆成逐項驗收標準，但舊資料沒有區分硬性或偏好，正式完成前要先分類")

    # 任務負責人：舊版是姓名文字（可能用「、」隔開多人）。在同一個專題的成員名單裡完全相同才建立，對不到的不猜
    for t in conn.execute("SELECT id, project_id, code, assignee FROM tasks WHERE assignee IS NOT NULL AND assignee <> ''").fetchall():
        missing = 0
        for name in dict.fromkeys(split_refs(t["assignee"])):
            m = conn.execute("SELECT id FROM members WHERE project_id=? AND name=?", (t["project_id"], name)).fetchall()
            if len(m) == 1:
                conn.execute("INSERT OR IGNORE INTO task_assignees (task_id, member_id, assigned_at) VALUES (?,?,?)",
                             (t["id"], m[0][0], ts))
            else:
                missing += 1
        if missing:
            issue("tasks", t["id"], "負責人無法對應名單",
                  f"任務 {t['code'] or t['id']} 有 {missing} 位負責人在成員名單中找不到或同名不只一位，沒有建立負責關係")

    # 成員同意：只依舊版能證明的範圍轉換。舊版的勾選框是「已同意使用其內容」，所以只轉成「使用內容」，
    # 不推定同意把資料傳給外部模型。沒勾的可能是沒問過，也可能是不同意，不推測，只標為未紀錄
    consented = conn.execute("SELECT id FROM members WHERE consent=1").fetchall()
    for (mid,) in consented:
        conn.execute("INSERT INTO member_consents (member_id, scope, decision, method, evidence, effective_at, recorded_by,"
                     " recorded_at) VALUES (?,'使用內容','同意','舊版勾選',?,NULL,'遷移',?)",
                     (mid, "舊版勾選「已同意使用其內容」。範圍只限使用內容，不包含傳送外部模型。原始取得時間與方式不詳", ts))
    unrecorded = conn.execute("SELECT COUNT(*) FROM members WHERE consent<>1 OR consent IS NULL").fetchone()[0]
    conn.execute("UPDATE members SET updated_at=? WHERE updated_at IS NULL", (ts,))

    # 文件與成果的路徑：能可靠對應的轉成相對路徑，其他保持原樣並列出
    converted = {"documents": 0, "submissions": 0}
    for table in ("documents", "submissions"):
        for r in conn.execute(f"SELECT id, project_id, path FROM {table} WHERE path IS NOT NULL AND path <> ''").fetchall():
            rel, why = paths.map_legacy(r["path"], r["project_id"], data_dir)
            if rel is None:
                issue(table, r["id"], "檔案路徑無法轉換", f"{table} 第 {r['id']} 筆：{why}。路徑保持原樣，程式不會讀寫這個位置")
            elif rel != r["path"]:
                conn.execute(f"UPDATE {table} SET path=? WHERE id=?", (rel, r["id"]))
                converted[table] += 1

    by_kind = {}
    for _, _, k in issues:
        by_kind[k] = by_kind.get(k, 0) + 1
    report = {"notes": notes, "issues_by_kind": by_kind, "paths_converted": converted,
              "consents_migrated": len(consented), "consents_unrecorded": unrecorded}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=1", (json.dumps(report, ensure_ascii=False),))
    run_script(conn, v1.APPEND_ONLY_TRIGGERS)
    run_script(conn, v1.guard_triggers(user_tables(conn), 1))  # 最後才加守門，之後只有新版程式能寫入
    conn.execute("PRAGMA user_version = 1")
    conn.execute(f"PRAGMA application_id = {APP_ID}")
    return report


def migrate_2(conn, data_dir):
    """第 2 版（D2，方案 C）：只新增欄位、資料表、索引與觸發器，不改寫既有資料。
    開始前確認資料庫確實是完整的第 1 版（版本、指紋、結構都要相同），有任何不同就停止。"""
    ts = now()
    if conn.execute("PRAGMA user_version").fetchone()[0] != 1 or conn.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
        raise Blocked("資料庫不是第 1 版，不能升到第 2 版。")
    row = conn.execute("SELECT checksum FROM schema_migrations WHERE version=1").fetchone()
    if not row or row[0] != schema_checksum(1):
        raise Blocked("第 1 版的結構指紋不符，可能是開發中的試用版建立的，為了安全先停止。")
    diffs = schema_check.compare(expected_schema(1), schema_check.describe(conn))
    if diffs:
        raise Blocked("資料庫結構和第 1 版程式預期的不同，為了不弄錯資料先停止：" + "、".join(diffs[:10]))
    for table, col, typ in v2.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    run_script(conn, v2.NEW_TABLES)
    run_script(conn, v2.APPEND_ONLY_TRIGGERS)
    # 守門改成第 2 版：D1 以前的程式（寫入版本 1）不能再寫入
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_guard_%'").fetchall():
        conn.execute(f"DROP TRIGGER {name}")
    run_script(conn, v1.guard_triggers(user_tables(conn), v2.MIN_WRITER))
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (2, ?, ?, ?)",
                 ("D2：組長標記、漏報、退回、風格建議、段落對應、評估事件、通知紀錄、工作租約", ts, schema_checksum(2)))
    report = {"added_columns": len(v2.ADD_COLUMNS), "existing_rows_changed": 0,
              "legacy_not_applicable_results": conn.execute("SELECT COUNT(*) FROM acceptance_results WHERE result='不適用'").fetchone()[0]}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=2", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 2")
    return report


def _require_exact(conn, version):
    """升級前確認資料庫確實是完整的第 version 版：版本、識別碼、指紋、結構都要相同，有任何不同就停止。"""
    if conn.execute("PRAGMA user_version").fetchone()[0] != version or conn.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
        raise Blocked(f"資料庫不是第 {version} 版，不能升級。")
    row = conn.execute("SELECT checksum FROM schema_migrations WHERE version=?", (version,)).fetchone()
    if not row or row[0] != schema_checksum(version):
        raise Blocked(f"第 {version} 版的結構指紋不符，可能是開發中的試用版建立的，為了安全先停止。")
    diffs = schema_check.compare(expected_schema(version), schema_check.describe(conn))
    if diffs:
        raise Blocked(f"資料庫結構和第 {version} 版程式預期的不同，為了不弄錯資料先停止：" + "、".join(diffs[:10]))


def _rebuild_guards(conn, min_writer):
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_guard_%'").fetchall():
        conn.execute(f"DROP TRIGGER {name}")
    run_script(conn, v1.guard_triggers(user_tables(conn), min_writer))


def migrate_3(conn, data_dir):
    """第 3 版（D3）：對話與統一確認。只新增資料表與觸發器，不改既有資料。"""
    _require_exact(conn, 2)
    run_script(conn, v3.NEW_TABLES)
    for table, col, typ in v3.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    _rebuild_guards(conn, v3.MIN_WRITER)  # D2 以前的程式不能再寫入
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (3, ?, ?, ?)",
                 ("D3：對話、統一確認", now(), schema_checksum(3)))
    report = {"existing_rows_changed": 0, "added_tables": ["conversations", "messages", "confirmations"],
              "added_columns": len(v3.ADD_COLUMNS)}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=3", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 3")
    return report


def migrate_4(conn, data_dir):
    """第 4 版（D4）：文件附件、修改副本與修訂明細、規則版本、階段凍結。只新增，不改既有資料。
    既有的寫作規則各記一筆「既有」版本，作為之後回滾的起點（只新增紀錄，規則本身不變）。"""
    _require_exact(conn, 3)
    run_script(conn, v4.NEW_TABLES)
    for table, col, typ in v4.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    run_script(conn, v4.APPEND_ONLY_TRIGGERS)
    ts = now()
    rules = conn.execute("SELECT * FROM rules ORDER BY id").fetchall()
    for r in rules:
        conn.execute("INSERT INTO rule_versions (rule_id, version_no, snapshot, change, changed_by, created_at)"
                     " VALUES (?, 1, ?, '既有', '升級程式', ?)", (r["id"], json.dumps(dict(r), ensure_ascii=False), ts))
    _rebuild_guards(conn, v4.MIN_WRITER)  # D3 以前的程式不能再寫入
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (4, ?, ?, ?)",
                 ("D4：文件附件、修改副本、規則版本、階段凍結", ts, schema_checksum(4)))
    report = {"existing_rows_changed": 0, "added_tables": ["uploads", "message_attachments", "revisions", "revision_items",
                                                           "rule_versions", "stage_freezes"],
              "added_columns": len(v4.ADD_COLUMNS), "rule_baselines": len(rules)}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=4", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 4")
    return report


def migrate_5(conn, data_dir):
    """第 5 版（D4 下半）：確認的執行租約與退回內容、退回對應確認、工作量依據、跨階段延續、任務包、匯出、抽籤、學期結束處理。
    只新增欄位、資料表、索引與觸發器，不改既有資料。"""
    _require_exact(conn, 4)
    for table, col, typ in v5.ADD_COLUMNS:  # 唯一索引會用到新欄位，先加欄位
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    run_script(conn, v5.NEW_TABLES)
    run_script(conn, v5.APPEND_ONLY_TRIGGERS)
    _rebuild_guards(conn, v5.MIN_WRITER)  # D4 上半以前的程式不能再寫入
    unfinished = conn.execute("SELECT COUNT(*) FROM confirmations WHERE status='拒絕' AND executed_at IS NULL").fetchone()[0]
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (5, ?, ?, ?)",
                 ("D4 下半：確認租約與退回內容、工作量依據、跨階段延續、任務包、匯出、抽籤、學期結束處理", now(), schema_checksum(5)))
    report = {"existing_rows_changed": 0, "added_columns": len(v5.ADD_COLUMNS),
              "added_tables": ["stage_links", "packages", "package_parts", "exports", "lottery_draws", "retention_runs"],
              "rejections_without_finish_time": unfinished,
              "note": "第 4 版以前的拒絕沒有記錄處理完成時間，升級後不會被當成中斷而重做（對帳只處理第 5 版之後的拒絕）"}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=5", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 5")
    return report


def migrate_6(conn, data_dir):
    """第 6 版（D5）：檔案操作日誌、記憶、偏好、Skills 版本、外部平台授權、文獻查證。只新增，不改既有資料。
    第 5 版留下的學期結束處理紀錄不改，升級報告列出已經標成完成的筆數，請依需要用新的核對功能重新檢查實際檔案。"""
    _require_exact(conn, 5)
    for table, col, typ in v6.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    run_script(conn, v6.NEW_TABLES)
    run_script(conn, v6.APPEND_ONLY_TRIGGERS)
    _rebuild_guards(conn, v6.MIN_WRITER)
    old_runs = conn.execute("SELECT COUNT(*) FROM retention_runs WHERE status='完成'").fetchone()[0]
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (6, ?, ?, ?)",
                 ("D5：檔案操作日誌、記憶、偏好、Skills 版本、外部平台授權、文獻查證", now(), schema_checksum(6)))
    report = {"existing_rows_changed": 0, "added_columns": len(v6.ADD_COLUMNS),
              "added_tables": ["retention_file_ops", "memory_items", "memory_versions", "preferences", "preference_history", "skills",
                               "skill_versions", "integrations", "integration_events", "literature_checks"],
              "v5_retention_runs_marked_done": old_runs,
              "note": "第 5 版的學期結束處理沒有逐檔紀錄，標成完成的請用 /api/retention-runs/{id}/verify 核對實際檔案"}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=6", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 6")
    return report


def migrate_7(conn, data_dir):
    """第 7 版（D6a）：評估資料來源可追溯。只新增欄位、資料表與觸發器，不改既有資料。
    既有專題各補一筆「未知」來源（依據：升級前建立），既有完成紀錄的來源保持空值（未記錄），都不推定為真實。"""
    _require_exact(conn, 6)
    for table, col, typ in v7.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    run_script(conn, v7.NEW_TABLES)
    ts = now()
    projects = [r[0] for r in conn.execute("SELECT id FROM projects ORDER BY id")]
    for pid in projects:
        conn.execute("INSERT INTO project_data_sources (project_id, data_type, basis, set_by, set_at)"
                     " VALUES (?, '未知', '第 7 版升級前建立，來源未記錄', '升級程式', ?)", (pid, ts))
    run_script(conn, v7.APPEND_ONLY_TRIGGERS)
    _rebuild_guards(conn, v7.MIN_WRITER)
    completions = conn.execute("SELECT COUNT(*) FROM task_completions").fetchone()[0]
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (7, ?, ?, ?)",
                 ("D6a：評估資料來源可追溯", ts, schema_checksum(7)))
    report = {"existing_rows_changed": 0, "added_columns": len(v7.ADD_COLUMNS), "added_tables": ["project_data_sources", "project_links", "external_intake"],
              "projects_marked_unknown": len(projects), "completions_without_source": completions,
              "note": "既有專題的來源一律記為未知，要計入真實成效請由組長逐一確認（POST /api/projects/{id}/data-source）"}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=7", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 7")
    return report


def migrate_8(conn, data_dir):
    """第 8 版（D6b）：評估資料記錄發生當下的來源。只新增欄位與索引，不改既有資料。
    既有事件與完成、判斷、版本的新欄位都是空值，評估時保守處理（記成真實的事件當未知，達成度不算），不推定。"""
    _require_exact(conn, 7)
    for table, col, typ in v8.ADD_COLUMNS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    run_script(conn, v8.NEW_TABLES)
    _rebuild_guards(conn, v8.MIN_WRITER)
    ts = now()
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("evaluation_events", "task_completions", "acceptance_results", "deliverable_versions")}
    real_events = conn.execute("SELECT COUNT(*) FROM evaluation_events WHERE data_type='真實'").fetchone()[0]
    conn.execute("INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (8, ?, ?, ?)",
                 ("D6b：評估資料記錄發生當下的來源", ts, schema_checksum(8)))
    report = {"existing_rows_changed": 0, "added_columns": len(v8.ADD_COLUMNS), "rows_without_source": counts,
              "legacy_real_events_now_unknown": real_events,
              "note": "既有評估事件中記成真實的，因為沒有當下來源證據，一律算未知，不算真實成效。既有完成、判斷、版本不算進達成度的真實結果"}
    conn.execute("UPDATE schema_migrations SET report=? WHERE version=8", (json.dumps(report, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 8")
    return report


MIGRATIONS = {1: migrate_1, 2: migrate_2, 3: migrate_3, 4: migrate_4, 5: migrate_5, 6: migrate_6, 7: migrate_7, 8: migrate_8}


def apply_all(conn, data_dir, target=None):
    """在一個交易裡把資料庫升到指定版本（預設最新版）。conn 要用 core.tx.open_conn 開（自動提交模式）。"""
    target = LATEST if target is None else target
    reports = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        v = current_version(conn)
        for n in range(v + 1, target + 1):
            reports[n] = MIGRATIONS[n](conn, data_dir)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return reports


def post_check(conn):
    """遷移後的檢查，全部在程式裡做，不依賴其他工具的結束代碼：
    完整性、外鍵孤兒（必須是 0）、版本與識別碼與結構指紋、結構和程式定義的完全相同（含 CHECK、部分索引、觸發器內容）。
    回傳問題清單（空的代表通過）。"""
    problems = []
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        problems.append("完整性檢查沒有通過")
    n = len(conn.execute("PRAGMA foreign_key_check").fetchall())
    if n:
        problems.append(f"有 {n} 筆外鍵孤兒")
    try:
        require_compatible(conn)
    except SchemaMismatch as e:
        problems.append(f"版本檢查沒有通過：{e}")
    if current_version(conn) != LATEST:
        problems.append("schema_migrations 的版本不正確")
    diffs = schema_check.compare(expected_schema(LATEST), schema_check.describe(conn))
    if diffs:
        problems.append("結構和程式定義的不同：" + "、".join(diffs[:10]))
    return problems
