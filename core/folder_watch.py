"""OneDrive（本機同步資料夾）唯讀監測（D6a）。

- 只讀組長加入專題讀取範圍的資料夾（project_links，平台 OneDrive），不跟隨捷徑或符號連結到範圍外，不修改、不刪除任何檔案
- 每個檔案依內容雜湊值判斷：新增、修改（版本變動）、無法讀取、尚未同步完成
  - 尚未同步完成：Windows 的雲端佔位檔（只在雲端、還沒下載到本機）、Office 暫存檔（~$ 開頭）、下載中的暫存檔、
    掃描期間大小還在變動的檔案。這些不讀內容，下次掃描再看
- 同一個檔案的同一個版本只記一次。掃描不會自動送審，送審照原本的流程（任務頁上傳或對話）由組長決定
"""
import hashlib
import json
import os
import stat
from pathlib import Path

import db
from core import connectors
from core.tx import RuleViolation, transaction

EXTS = {".docx", ".pptx", ".pdf", ".txt", ".md", ".ipynb", ".xlsx", ".csv", ".py", ".zip"}
TEMP_PREFIX = ("~$", ".~")
TEMP_SUFFIX = (".tmp", ".partial", ".crdownload", ".download")
CLOUD_ONLY = 0x400000 | 0x40000 | 0x1000   # RECALL_ON_DATA_ACCESS、RECALL_ON_OPEN、OFFLINE
MAX_FILES = 2000
MAX_BYTES = 200 * 1024 * 1024


FILE_ATTRIBUTE_REPARSE_POINT = 0x400
CLOUD_TAG_MASK, CLOUD_TAG = 0xFFFF0FFF, 0x9000001A   # OneDrive 雲端檔案的重解析標記（IO_REPARSE_TAG_CLOUD 系列）


def _key(rel):
    return "file:" + hashlib.sha256(rel.encode("utf-8")).hexdigest()[:24]


def _pending(st, name):
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & CLOUD_ONLY:
        return "雲端佔位檔，還沒有下載到本機"
    if name.startswith(TEMP_PREFIX) or name.lower().endswith(TEMP_SUFFIX):
        return "暫存檔或下載中的檔案"
    return None


def _lstat(path):
    return os.lstat(path)


def unsafe_link(st):
    """D6b：這個項目是不是會把讀取帶到別處的連結。符號連結、Windows junction 與其他重解析點都算，
    只有 OneDrive 雲端檔案的重解析點（佔位檔或已同步檔）例外。回傳原因或 None。"""
    if stat.S_ISLNK(st.st_mode):
        return "符號連結，不跟隨"
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        tag = getattr(st, "st_reparse_tag", 0)
        if (tag & CLOUD_TAG_MASK) == CLOUD_TAG:
            return None
        return "重解析點（junction 或其他連結），不跟隨"
    return None


def _inside(path, root):
    """實際指向的位置是否還在授權資料夾裡（解析所有連結後比對）。"""
    try:
        real = Path(os.path.realpath(path))
    except OSError:
        return False
    return real == root or root in real.parents


def _hash(path, f=None):
    """讀內容算雜湊。f 是已經通過安全檢查、開好的檔案（D6b 一律這樣用），path 只用來辨識。"""
    h = hashlib.sha256()
    if f is None:
        raise _Unsafe("沒有經過安全檢查的檔案不讀")
    for block in iter(lambda: f.read(1 << 20), b""):
        h.update(block)
    return h.hexdigest()


def _safe_hash(path, root, st1):
    """D6b：開檔後確認開到的就是剛才檢查過的檔案（防止檢查後被換成連結），而且仍在授權資料夾裡，才讀內容。"""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (st1.st_dev, st1.st_ino) or not st.st_ino:
            raise _Unsafe("開檔時檔案已經被替換，沒有讀取")
        if not _inside(path, root):
            raise _Unsafe("檔案實際位置不在授權資料夾裡，沒有讀取")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return _hash(path, f)
    finally:
        os.close(fd)


class _Unsafe(Exception):
    pass


def _root(lk):
    """授權資料夾本身的檢查：存在、不是連結或 junction、實際位置沒有變（被移動或替換成連結時拒絕）。"""
    root = Path(lk["target"])
    try:
        st = _lstat(root)
    except OSError:
        raise RuleViolation("找不到這個資料夾（可能被移動、改名，或 OneDrive 沒有同步）。") from None
    why = unsafe_link(st)
    if why or not stat.S_ISDIR(st.st_mode):
        raise RuleViolation("授權資料夾變成連結或不是資料夾，為了安全不掃描。請重新加入讀取範圍。")
    real = Path(os.path.realpath(root))
    if real != root:
        raise RuleViolation("授權資料夾的實際位置和加入時不同（路徑中有連結或被移動），為了安全不掃描。")
    rows=db.query("SELECT detail FROM integration_events WHERE platform='OneDrive' AND kind=? ORDER BY id DESC LIMIT 1",
                  (f"範圍身分:{lk['id']}",))
    if not rows or json.loads(rows[0]["detail"]) != [st.st_dev,st.st_ino]:
        raise RuleViolation("授權目錄已替換或缺少身分紀錄，請停用並重新加入。")
    return real

def _still_active(c, link_id):
    if not c.execute("SELECT 1 FROM project_links WHERE id=? AND disabled_at IS NULL",(link_id,)).fetchone():
        raise RuleViolation("已停用此讀取範圍，掃描中止。")


def scan(link_id, by="資料夾監測"):
    if os.getenv("TEAMLEAD_FORMAL") == "1":
        raise RuleViolation("Windows 連結及雲端檔安全複驗尚未通過，正式站禁止主動掃描。")
    lk = connectors.link(link_id)
    if lk["platform"] != "OneDrive":
        raise RuleViolation("這個讀取範圍不是 OneDrive 資料夾。")
    root = _root(lk)
    known = {}
    for r in db.query("SELECT item_key, item_version, state FROM external_intake WHERE link_id=? ORDER BY id", (link_id,)):
        if r["state"] in ("新增", "修改"):
            known[r["item_key"]] = r["item_version"]
    results, skipped, count = [], [], 0
    stack = [root]
    while stack:
        _root(connectors.link(link_id))
        d = stack.pop()
        try:
            dst = _lstat(d)
        except OSError:
            skipped.append({"path": d.relative_to(root).as_posix() or ".", "reason": "資料夾讀不到"})
            continue
        why = unsafe_link(dst)
        if why or not _inside(d, root):  # 下降前再確認一次（可能在掃描途中被換成連結）
            skipped.append({"path": d.relative_to(root).as_posix(), "reason": why or "實際位置不在授權資料夾裡"})
            continue
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            skipped.append({"path": d.relative_to(root).as_posix() or ".", "reason": "資料夾讀不到"})
            continue
        subdirs = []
        for e in entries:
            path = Path(e.path)
            rel = path.relative_to(root).as_posix()
            try:
                st1 = _lstat(path)
            except OSError as ex:
                results.append(_note(link_id, _key(rel), f"error:{type(ex).__name__}", rel, "無法讀取", f"讀不到（{type(ex).__name__}）"))
                continue
            link_why = unsafe_link(st1)
            if link_why:
                skipped.append({"path": rel, "reason": link_why})
                continue
            if stat.S_ISDIR(st1.st_mode):
                if not e.name.startswith("."):
                    subdirs.append(path)
                continue
            name = e.name
            temp = name.startswith(TEMP_PREFIX) or name.lower().endswith(TEMP_SUFFIX)
            if path.suffix.lower() not in EXTS and not temp:
                continue
            count += 1
            if count > MAX_FILES:
                results.append({"file": "（其他檔案）", "state": "略過", "note": f"超過 {MAX_FILES} 個檔案，請縮小資料夾範圍"})
                stack = []
                break
            key = _key(rel)
            why = _pending(st1, name)
            if why:
                results.append(_note(link_id, key, f"pending:{int(st1.st_mtime)}:{st1.st_size}", rel, "尚未同步完成", why))
                continue
            if not stat.S_ISREG(st1.st_mode):
                continue
            if st1.st_size > MAX_BYTES:
                results.append(_note(link_id, key, f"big:{st1.st_size}", rel, "略過", "檔案太大，沒有讀取"))
                continue
            try:
                _root(connectors.link(link_id))
                digest = _hash_checked(path, root, st1)
                _root(connectors.link(link_id))
                st2 = path.stat()
            except _Unsafe as ex:
                count -= 1
                skipped.append({"path": rel, "reason": str(ex)})
                continue
            except OSError as ex:
                results.append(_note(link_id, key, f"error:{type(ex).__name__}", rel, "無法讀取", f"讀不到（{type(ex).__name__}）"))
                continue
            if (st2.st_size, st2.st_mtime_ns) != (st1.st_size, st1.st_mtime_ns):
                results.append(_note(link_id, key, f"pending:{int(st2.st_mtime)}:{st2.st_size}", rel, "尚未同步完成",
                                     "讀取時檔案還在變動（可能正在同步）"))
                continue
            if known.get(key) == digest:
                continue
            state = "修改" if key in known else "新增"
            results.append(_note(link_id, key, digest, rel, state, "內容和上次不同，版本有變動" if state == "修改" else None))
            known[key] = digest
        stack.extend(reversed(subdirs))
    with transaction() as c:
        _still_active(c,link_id)
        from core import integrations
        integrations._event(c, "OneDrive", "讀取", {"ok": True, "link_id": link_id, "changes": len(results),
                                                  "skipped": len(skipped)}, simulated=False, by=by)
    return {"link_id": link_id, "changes": results, "scanned": count, "skipped": skipped,
            "note": "只讀取，不會修改或刪除檔案，也不會自動送審。連結、junction 與實際位置在範圍外的項目不讀，列在 skipped"}


def _hash_checked(path, root, st1):
    """先做安全檢查，再計算雜湊（測試可以攔截 _hash 觀察是否讀了內容）。"""
    if not _inside(path, root):
        raise _Unsafe("檔案實際位置不在授權資料夾裡，沒有讀取")
    return _safe_hash(path, root, st1)  # 開檔後核對身分與位置，不符時丟出 _Unsafe，通過才讀內容


def _note(link_id, key, version, rel, state, note):
    with transaction() as c:
        _still_active(c,link_id)
        c.execute("INSERT OR IGNORE INTO external_intake (link_id, item_key, item_version, title, state, note, simulated, seen_at)"
                  " VALUES (?,?,?,?,?,?,0,?)", (link_id, key, version, rel[:200], state, note, db.now()))
    return {"file": rel, "state": state, "note": note}
