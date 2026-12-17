"""資料庫升級（遷移）。只用 Python 內建模組。

    python tools/migrate.py              試跑：複製一份資料庫到暫存區升級，輸出報告，原本的資料庫完全不動
    python tools/migrate.py --apply      正式升級：會先要求輸入「確認」

正式升級的步驟（任何一步失敗都換回原本的資料庫）：
1. 取得維護鎖，網頁與背景檢查暫停讀寫
2. 建立「遷移前」備份並驗證（這種備份不會被自動清理刪掉）
3. 在副本上升級，檢查完整性、外鍵、版本號，以及每張舊表的筆數沒有變少
4. 原本的資料庫改名保留（data 旁邊的 data_before_v1_時間.db），副本換上
5. 換上後再檢查一次

報告只有筆數、編號與原因，不含組員姓名與文件內容，可以貼給別人看。
"""
import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import maintenance  # noqa: E402
from core import migrations, tx  # noqa: E402

DB_NAME = "teamlead.db"


class MigrateError(Exception):
    pass


def default_data_dir():
    import db
    return db.DATA_DIR


def _copy_db(src, dest):
    """用 SQLite 的備份功能複製（來源以唯讀開啟），不會讀到寫到一半的狀態。"""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dest)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _counts(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return migrations.counts(conn)
    finally:
        conn.close()


def _issues(conn, limit=8):
    out = {}
    for kind, n in conn.execute("SELECT kind, COUNT(*) FROM migration_issues GROUP BY kind ORDER BY kind"):
        examples = [r[0] for r in conn.execute("SELECT detail FROM migration_issues WHERE kind=? ORDER BY id LIMIT ?",
                                               (kind, limit))]
        out[kind] = {"count": n, "examples": examples}
    return out


def _migrate_file(db_file, data_dir):
    """在指定的資料庫檔案上升級並檢查。回傳報告。失敗時丟出例外。"""
    before = _counts(db_file)
    conn = tx.open_conn(db_file, check_version=False)
    try:
        v0 = migrations.current_version(conn)
        blocking, notes = migrations.precheck(conn) if v0 < migrations.LATEST else ([], [])
        if blocking:
            raise migrations.Blocked("\n".join(blocking))
        reports = migrations.apply_all(conn, data_dir)
        problems = migrations.post_check(conn)
        issues = _issues(conn) if "migration_issues" in migrations.user_tables(conn) else {}
    finally:
        conn.close()
    after = _counts(db_file)
    from core.schema_v1 import LEGACY_UNUSED
    shrunk = [f"{t}：{before[t]} → {after.get(t, 0)}" for t in before
              if t not in LEGACY_UNUSED and after.get(t, 0) < before[t]]
    if shrunk:
        problems.append("舊資料的筆數變少：" + "、".join(shrunk))
    return {"from_version": v0, "to_version": migrations.LATEST, "notes": notes, "problems": problems,
            "before": before, "after": after, "issues": issues,
            "details": {str(k): v for k, v in reports.items()}}


def dry_run(data_dir=None):
    data_dir = Path(data_dir or default_data_dir())
    src = data_dir / DB_NAME
    if not src.exists():
        raise MigrateError(f"找不到資料庫：{src}")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / DB_NAME
        _copy_db(src, copy)
        report = _migrate_file(copy, data_dir)
    report["mode"] = "試跑（原本的資料庫沒有變動）"
    return report


def apply(data_dir=None, out_dir=None, root=ROOT):
    """正式升級。回傳報告（含遷移前備份的位置與舊資料庫保留的位置）。"""
    import backup
    data_dir = Path(data_dir or default_data_dir())
    src = data_dir / DB_NAME
    if not src.exists():
        raise MigrateError(f"找不到資料庫：{src}")
    with maintenance.hold(data_dir, "資料庫升級", require_stopped=True):
        conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            if migrations.current_version(conn) >= migrations.LATEST:
                return {"mode": "已經是最新版，沒有變動", "problems": []}
        finally:
            conn.close()
        for suffix in ("-journal", "-wal"):
            if Path(str(src) + suffix).exists():
                raise MigrateError(f"資料庫旁邊有 {DB_NAME}{suffix}，代表有寫到一半的資料。請先完整關閉程式再升級。")
        if backup._db_in_use(src):
            raise MigrateError("資料庫正在被其他程式使用，請先關閉網頁程式與背景檢查。")
        bak, _ = backup.create(data_dir, out_dir, reason="資料庫升級前自動備份", root=root, kind="遷移前")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        staging = data_dir / f"{DB_NAME}.migrating"
        staging.unlink(missing_ok=True)
        _copy_db(src, staging)
        try:
            report = _migrate_file(staging, data_dir)
            if report["problems"]:
                raise MigrateError("升級後的檢查沒有通過：" + "、".join(report["problems"]))
        except BaseException:
            staging.unlink(missing_ok=True)
            raise
        kept = data_dir.with_name(f"{data_dir.name}_before_v{migrations.LATEST}_{stamp}.db")
        shutil.move(str(src), str(kept))
        try:
            staging.rename(src)
            conn = tx.open_conn(src, check_version=False)
            try:
                problems = migrations.post_check(conn)
            finally:
                conn.close()
            if problems:
                raise MigrateError("換上後的檢查沒有通過：" + "、".join(problems))
        except BaseException:
            if src.exists():
                src.replace(data_dir.with_name(f"{data_dir.name}_failed_v{migrations.LATEST}_{stamp}.db"))
            shutil.move(str(kept), str(src))
            staging.unlink(missing_ok=True)
            raise
    report.update(mode="正式升級完成", backup=str(bak), previous_db=str(kept))
    return report


def render(report):
    lines = [f"模式：{report['mode']}"]
    if "from_version" in report:
        lines.append(f"版本：第 {report['from_version']} 版 → 第 {report['to_version']} 版")
    for n in report.get("notes", []):
        lines.append(f"提醒：{n}")
    lines.append("檢查：" + ("全部通過" if not report.get("problems") else "沒有通過，" + "、".join(report["problems"])))
    if report.get("before"):
        lines.append("\n== 各表筆數（升級前 → 升級後） ==")
        for t in sorted(set(report["before"]) | set(report["after"])):
            b, a = report["before"].get(t, "—"), report["after"].get(t, "（已移除）")
            lines.append(f"{t}：{b} → {a}")
    for v, d in report.get("details", {}).items():
        lines.append(f"\n== 第 {v} 版的轉換結果 ==")
        if "paths_converted" in d:
            lines.append(f"文件路徑改成相對路徑：{d['paths_converted']['documents']} 筆，成果路徑：{d['paths_converted']['submissions']} 筆")
            lines.append(f"成員同意：轉成紀錄 {d['consents_migrated']} 位（舊版有勾選，範圍只限使用內容，不含傳送外部模型），"
                         f"沒有紀錄 {d['consents_unrecorded']} 位（舊版沒勾，可能是沒問過也可能是不同意，不推測）")
        if "added_tables" in d:
            lines.append(f"新增資料表：{'、'.join(d['added_tables'])}，既有資料修改 {d['existing_rows_changed']} 筆（只新增結構）")
        elif "existing_rows_changed" in d:
            lines.append(f"新增欄位 {d['added_columns']} 個，既有資料修改 {d['existing_rows_changed']} 筆（只新增結構）")
            if d.get("legacy_not_applicable_results"):
                lines.append(f"舊的「不適用」驗收判斷 {d['legacy_not_applicable_results']} 筆保留原貌，"
                             "之後不能再新增「不適用」（正式驗收只有已達成、未達成、無法判定）")
    if report.get("issues"):
        lines.append("\n== 待確認項目（沒有寫入、沒有合併、沒有推測） ==")
        for kind, info in report["issues"].items():
            lines.append(f"[{kind}] {info['count']} 項")
            for e in info["examples"]:
                lines.append(f"  - {e}")
            if info["count"] > len(info["examples"]):
                lines.append(f"  - ……另外 {info['count'] - len(info['examples'])} 項")
    if report.get("backup"):
        lines.append(f"\n遷移前備份：{report['backup']}")
        lines.append(f"原本的資料庫保留在：{report['previous_db']}")
        lines.append("要退回：關閉程式後把上面保留的檔案改名回 data\\teamlead.db，再用舊版程式開啟。")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="組長小助理資料庫升級")
    ap.add_argument("--apply", action="store_true", help="正式升級（預設只試跑）")
    ap.add_argument("--data", help="資料資料夾（預設是程式使用的 data）")
    ap.add_argument("--out", help="備份存放位置（預設 backups）")
    ap.add_argument("--yes", action="store_true", help="不再詢問（測試用）")
    ap.add_argument("--json", help="把報告另外存成 JSON 檔")
    a = ap.parse_args(argv)
    try:
        if a.apply:
            if not a.yes:
                ans = input("正式升級會先建立備份，再修改資料庫結構。確定要升級嗎？輸入「確認」繼續：")
                if ans.strip() != "確認":
                    print("已取消，沒有任何變動。")
                    return 1
            report = apply(a.data, a.out)
        else:
            report = dry_run(a.data)
    except (MigrateError, migrations.Blocked, maintenance.MaintenanceLocked) as e:
        print(f"沒有升級：{e}")
        return 1
    print(render(report))
    if a.json:
        Path(a.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not report.get("problems") else 1


if __name__ == "__main__":
    sys.exit(main())
