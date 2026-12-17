"""本機完整備份與還原（只在你的電腦上用，不要交給外部 AI）。

備份內容：資料庫、data 底下的所有檔案（上傳文件、成果、模型原始回覆）、skills、soul.md、.streamlit/config.toml。
一律排除：.env、.streamlit/secrets.toml、資料庫的暫存檔（-wal、-shm、-journal）。

使用方式（在專題資料夾執行）：
    python tools/backup.py create --reason "遷移前"     建立備份
    python tools/backup.py list                         列出備份
    python tools/backup.py verify backups/xxx.zip       檢查備份是否完整、能不能還原
    python tools/backup.py restore backups/xxx.zip      還原（會先自動備份目前狀態，舊資料改名保留，不刪除）

只用 Python 內建模組，不需要安裝任何套件。
"""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import maintenance  # noqa: E402
DB_NAME = "teamlead.db"
SECRET_NAMES = {".env", "secrets.toml"}  # 檔名完全相同就排除
SKIP_SUFFIXES = ("-wal", "-shm", "-journal")
CONFIG_ITEMS = ["skills", "soul.md", ".streamlit/config.toml", ".env.example", "requirements.txt"]
FORMAT = 1
# 備份種類：每日（自動清理只會刪這一種，保留 14 天）、遷移前與重大更新前（保留到新版驗證完成，由組長決定何時刪）、
# 還原前（還原時自動建立）、手動
KINDS = ("每日", "遷移前", "重大更新前", "還原前", "手動")
DAILY_KEEP_DAYS = 14
DAILY_MIN_KEEP = 3  # 不論日期，至少保留最新 3 份可用的每日備份


class BackupError(Exception):
    pass


def default_data_dir():
    env = os.getenv("TEAMLEAD_DATA_DIR")
    return Path(env) if env else ROOT / "data"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_secret(path):
    return path.name in SECRET_NAMES or path.name.startswith(".env") and path.name != ".env.example"


def _table_counts(conn):
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def _integrity(conn):
    return conn.execute("PRAGMA integrity_check").fetchone()[0]


def _snapshot_db(db_path, dest):
    """用 SQLite 內建的備份功能複製資料庫：程式開著也能得到一致的版本，不會讀到寫到一半的資料。"""
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
        counts_src = _table_counts(src)
    finally:
        src.close()
    try:
        ok = _integrity(dst)
        counts_dst = _table_counts(dst)
    finally:
        dst.close()
    if ok != "ok":
        raise BackupError(f"備份出來的資料庫完整性檢查失敗：{ok}")
    if counts_src != counts_dst:
        raise BackupError("備份前後的資料筆數不一致，已停止。")
    return counts_dst


def _collect(data_dir, root):
    """回傳 [(zip 內路徑, 實際路徑)]，不含資料庫本身與秘密檔案。"""
    items = []
    if data_dir.exists():
        for p in sorted(data_dir.rglob("*")):
            if not p.is_file() or _is_secret(p) or p.name.endswith(SKIP_SUFFIXES):
                continue
            if p.resolve() == (data_dir / DB_NAME).resolve():
                continue
            items.append(("data/" + p.relative_to(data_dir).as_posix(), p))
    for name in CONFIG_ITEMS:
        p = root / name
        if p.is_file() and not _is_secret(p):
            items.append(("config/" + name, p))
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and not _is_secret(f) and "__pycache__" not in f.parts:
                    items.append(("config/" + f.relative_to(root).as_posix(), f))
    return items


def _app_version(root):
    log = root / "開發紀錄.md"
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines()[:10]:
            if "版本" in line:
                return line.strip()
    return ""


def create(data_dir=None, out_dir=None, reason="", root=ROOT, kind="手動"):
    if kind not in KINDS:
        raise BackupError(f"備份種類只能是：{'、'.join(KINDS)}")
    data_dir = Path(data_dir or default_data_dir())
    out_dir = Path(out_dir or root / "backups")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    final = out_dir / f"teamlead_backup_{stamp}.zip"
    manifest = {"format": FORMAT, "created_at": datetime.now().isoformat(timespec="seconds"), "reason": reason, "kind": kind,
                "app_version": _app_version(root), "excluded": sorted(SECRET_NAMES) + [".env*", "*-wal", "*-shm"],
                "database": None, "files": []}
    with tempfile.TemporaryDirectory() as tmp:
        db_path = data_dir / DB_NAME
        if db_path.exists():
            snap = Path(tmp) / DB_NAME
            counts = _snapshot_db(db_path, snap)
            manifest["database"] = {"path": "data/" + DB_NAME, "sha256": _sha256(snap), "tables": counts,
                                    "integrity": "ok"}
        items = _collect(data_dir, root)
        part = out_dir / (final.name + ".part")  # 寫完並驗證後才改成正式檔名，中途失敗不會留下壞掉的備份
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            if manifest["database"]:
                z.write(snap, manifest["database"]["path"])
            for arc, p in items:
                z.write(p, arc)
                manifest["files"].append({"path": arc, "sha256": _sha256(p), "size": p.stat().st_size})
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    try:
        verify(part)
    except BackupError:
        part.unlink(missing_ok=True)
        raise
    part.rename(final)
    return final, manifest


def _safe_arcname(name):
    """壓縮檔內的路徑只能是 data/ 或 config/ 底下的相對路徑，不能跳出資料夾。"""
    if not name or name.startswith(("/", "\\")) or "\\" in name or ":" in name or name.endswith("/"):
        return False
    parts = name.split("/")
    return all(p not in ("", ".", "..") for p in parts)


def _is_secret_name(name):
    n = Path(name).name
    return n in SECRET_NAMES or (n.startswith(".env") and n != ".env.example")


def verify(zip_path):
    """嚴格驗證：壓縮檔裡每一個項目都必須列在 manifest 並通過 sha256 比對。
    出現 manifest 沒列的檔案、重複路徑、資料夾項目、不安全路徑、秘密檔名，一律拒絕。全部通過才回傳 manifest。"""
    zip_path = Path(zip_path)
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        raise BackupError(f"不是有效的壓縮檔：{e}") from e
    with z:
        names = z.namelist()
        if len(names) != len(set(names)):
            raise BackupError("壓縮檔裡有重複的路徑。")
        if "manifest.json" not in names:
            raise BackupError("備份裡沒有 manifest.json，無法確認內容。")
        try:
            manifest = json.loads(z.read("manifest.json"))
        except ValueError as e:
            raise BackupError("manifest.json 格式錯誤。") from e
        if manifest.get("format") != FORMAT:
            raise BackupError(f"不支援的備份格式：{manifest.get('format')}")
        listed = [f["path"] for f in manifest.get("files", [])]
        db_info = manifest.get("database")
        if db_info:
            listed.append(db_info["path"])
        if len(listed) != len(set(listed)):
            raise BackupError("manifest 裡有重複的路徑。")
        for name in listed:
            if not _safe_arcname(name) or not name.startswith(("data/", "config/")):
                raise BackupError(f"manifest 裡有不安全的路徑：{name}")
            if _is_secret_name(name):
                raise BackupError(f"備份裡出現不該有的秘密檔案：{name}")
        extra = set(names) - set(listed) - {"manifest.json"}
        if extra:
            raise BackupError(f"壓縮檔裡有 manifest 沒列出的項目：{sorted(extra)[:5]}")
        missing = set(listed) - set(names)
        if missing:
            raise BackupError(f"缺少檔案：{sorted(missing)[:5]}")
        for f in manifest.get("files", []):
            if hashlib.sha256(z.read(f["path"])).hexdigest() != f["sha256"]:
                raise BackupError(f"檔案內容和建立時不同：{f['path']}")
        if db_info:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / DB_NAME
                p.write_bytes(z.read(db_info["path"]))
                _check_db_file(p, db_info)
    return manifest


def _check_db_file(path, db_info):
    if _sha256(path) != db_info["sha256"]:
        raise BackupError("資料庫檔案和建立時不同。")
    conn = sqlite3.connect(path)
    try:
        if _integrity(conn) != "ok":
            raise BackupError("資料庫完整性檢查失敗。")
        if _table_counts(conn) != db_info["tables"]:
            raise BackupError("資料庫筆數和建立時不同。")
    finally:
        conn.close()


def _db_in_use(db_path):
    """程式或背景檢查正在用資料庫時，不能還原。"""
    if not db_path.exists():
        return False
    conn = sqlite3.connect(db_path, timeout=1)
    try:
        conn.execute("BEGIN EXCLUSIVE")
        conn.rollback()
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        conn.close()


def restore(zip_path, data_dir=None, out_dir=None, root=ROOT):
    """還原 data。整個過程持有維護鎖，網頁與背景檢查都不能讀寫資料庫。
    步驟：驗證備份 → 取得維護鎖 → 確認資料庫沒人用 → 備份目前狀態 → 解到暫存資料夾並再驗證一次
    → 目前的 data 改名保留 → 暫存資料夾換上 → 檢查換上的資料庫。任何一步失敗都換回原本的 data。
    skills、soul.md 等設定不直接覆蓋，放到 restored_config_時間 資料夾讓你自己比較。"""
    data_dir = Path(data_dir or default_data_dir())
    manifest = verify(zip_path)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    staging = data_dir.parent / f"{data_dir.name}_restore_tmp_{stamp}"
    kept = data_dir.parent / f"{data_dir.name}_before_restore_{stamp}"
    cfg_dir = root / f"restored_config_{stamp}"
    with maintenance.hold(data_dir, f"還原 {Path(zip_path).name}", require_stopped=True):
        if _db_in_use(data_dir / DB_NAME):
            raise BackupError("資料庫正在使用中。請先關閉組長小助理和背景檢查，再還原。")
        safety = None
        if data_dir.exists():
            safety, _ = create(data_dir, out_dir, reason=f"還原 {Path(zip_path).name} 前自動備份", root=root, kind="還原前")
        swapped = False
        try:
            with zipfile.ZipFile(zip_path) as z:
                for name in z.namelist():
                    if name == "manifest.json":
                        continue
                    target = (staging / name[len("data/"):]) if name.startswith("data/") else (cfg_dir / name[len("config/"):])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(z.read(name))
            if manifest.get("database"):
                _check_db_file(staging / DB_NAME, manifest["database"])
            elif not staging.exists():
                staging.mkdir(parents=True)
            if data_dir.exists():
                data_dir.rename(kept)
            staging.rename(data_dir)
            swapped = True
            if manifest.get("database"):
                conn = sqlite3.connect(data_dir / DB_NAME)
                try:
                    if _integrity(conn) != "ok":
                        raise BackupError("換上後的資料庫完整性檢查失敗。")
                finally:
                    conn.close()
        except Exception as e:
            # 失敗回滾：把換上的資料移開，原本的 data 換回來
            if swapped and data_dir.exists():
                data_dir.rename(data_dir.parent / f"{data_dir.name}_failed_restore_{stamp}")
            if kept.exists() and not data_dir.exists():
                kept.rename(data_dir)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)  # 只刪這次解開的暫存檔
            if isinstance(e, BackupError):
                raise
            raise BackupError(f"還原失敗，已換回原本的資料：{type(e).__name__}：{e}") from e
    return {"manifest": manifest, "safety_backup": safety, "previous_data": kept if kept.exists() else None,
            "config_for_review": cfg_dir if cfg_dir.exists() else None}


def list_backups(out_dir=None, root=ROOT):
    out_dir = Path(out_dir or root / "backups")
    rows = []
    for p in sorted(out_dir.glob("teamlead_backup_*.zip")):
        try:
            with zipfile.ZipFile(p) as z:
                m = json.loads(z.read("manifest.json"))
            rows.append((p, m.get("created_at", ""), f"[{m.get('kind', '手動')}] {m.get('reason', '')}"))
        except Exception:
            rows.append((p, "", "（無法讀取，可能已損壞）"))
    return rows


def has_daily_today(out_dir=None, root=ROOT, today=None):
    today = (today or datetime.now()).date().isoformat()
    out_dir = Path(out_dir or root / "backups")
    for p in out_dir.glob("teamlead_backup_*.zip"):
        try:
            with zipfile.ZipFile(p) as z:
                m = json.loads(z.read("manifest.json"))
        except Exception:
            continue
        if m.get("kind") == "每日" and str(m.get("created_at", "")).startswith(today):
            return True
    return False


def prune(out_dir=None, root=ROOT, now=None, apply=False, keep_days=DAILY_KEEP_DAYS):
    """自動清理：只刪「每日」備份中超過保留天數的。預設只列出、不刪（apply=True 才刪）。

    保護規則：
    - 遷移前、重大更新前、還原前、手動備份一律不刪
    - 無法讀取或驗證失敗的檔案不刪（可能是唯一的線索，交給組長判斷）
    - 不論日期，至少留下最新 3 份通過驗證的每日備份
    回傳 [(檔案, 動作, 原因)]
    """
    out_dir = Path(out_dir or root / "backups")
    now = now or datetime.now()
    daily, plan = [], []
    for p in sorted(out_dir.glob("teamlead_backup_*.zip")):
        try:
            m = verify(p)
        except BackupError as e:
            plan.append((p, "保留", f"驗證失敗，不自動刪除：{e}"))
            continue
        kind = m.get("kind", "手動")
        if kind != "每日":
            plan.append((p, "保留", f"{kind}備份不會自動刪除"))
            continue
        try:
            created = datetime.fromisoformat(m["created_at"])
        except (KeyError, ValueError):
            plan.append((p, "保留", "建立時間無法判斷"))
            continue
        daily.append((created, p))
    daily.sort(reverse=True)
    for i, (created, p) in enumerate(daily):
        age = (now - created).days
        if i < DAILY_MIN_KEEP:
            plan.append((p, "保留", f"最新的 {DAILY_MIN_KEEP} 份每日備份之一"))
        elif age > keep_days:
            plan.append((p, "刪除", f"每日備份，已經 {age} 天（保留 {keep_days} 天）"))
        else:
            plan.append((p, "保留", f"每日備份，{age} 天"))
    if apply:
        for p, action, _ in plan:
            if action == "刪除":
                p.unlink()
    return plan


def main(argv=None):
    ap = argparse.ArgumentParser(description="組長小助理本機備份與還原")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create"); c.add_argument("--reason", default="手動備份"); c.add_argument("--data"); c.add_argument("--out")
    c.add_argument("--kind", default="手動", choices=KINDS)
    pr = sub.add_parser("prune", help="清理超過 14 天的每日備份（預設只列出）"); pr.add_argument("--out")
    pr.add_argument("--apply", action="store_true", help="真的刪除列為「刪除」的檔案")
    l = sub.add_parser("list"); l.add_argument("--out")
    v = sub.add_parser("verify"); v.add_argument("zip")
    r = sub.add_parser("restore"); r.add_argument("zip"); r.add_argument("--data"); r.add_argument("--out")
    r.add_argument("--yes", action="store_true", help="不再詢問，直接還原")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "create":
            path, m = create(a.data, a.out, a.reason, kind=a.kind)
            db_info = m["database"]
            print(f"已建立並驗證備份：{path}")
            print(f"資料庫：{'有，' + str(sum(db_info['tables'].values())) + ' 筆資料' if db_info else '沒有找到'}，其他檔案 {len(m['files'])} 個")
        elif a.cmd == "list":
            for p, when, why in list_backups(a.out):
                print(f"{p.name}　{when}　{why}")
        elif a.cmd == "prune":
            plan = prune(a.out, apply=a.apply)
            for p, action, why in plan:
                print(f"{action}　{p.name}　{why}")
            n = sum(1 for _, x, _ in plan if x == "刪除")
            print(("已刪除" if a.apply else "試跑：會刪除") + f" {n} 份。" + ("" if a.apply else "確認後加 --apply 才會真的刪除。"))
        elif a.cmd == "verify":
            m = verify(a.zip)
            print(f"備份完整，可以還原。建立時間 {m['created_at']}，原因：{m['reason']}")
        elif a.cmd == "restore":
            if not a.yes:
                ans = input("還原會用備份取代目前的 data（目前的 data 會先備份並改名保留）。確定嗎？輸入 yes 繼續：")
                if ans.strip().lower() != "yes":
                    print("已取消。")
                    return 1
            res = restore(a.zip, a.data, a.out)
            print("還原完成。")
            if res["safety_backup"]:
                print(f"還原前的狀態已備份到：{res['safety_backup']}")
            if res["previous_data"]:
                print(f"原本的 data 改名保留在：{res['previous_data']}")
            if res["config_for_review"]:
                print(f"備份裡的 skills 與設定放在：{res['config_for_review']}（沒有覆蓋目前的設定，請自行比較）")
    except BackupError as e:
        print(f"失敗：{e}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
