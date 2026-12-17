"""維護鎖：還原、遷移這類會替換整份資料的工作，執行期間要讓網頁、背景檢查都不能讀寫資料庫。

做法：在 data 資料夾旁邊建立一個鎖檔（用作業系統的「不存在才建立」，兩個程序不會同時拿到）。
db.connect() 每次開資料庫前檢查鎖檔，鎖住時直接拒絕，避免讀到替換到一半的資料。
鎖檔不會自動刪除別人的鎖：程式異常結束留下的鎖，要確認沒有還原或遷移在進行後，由使用者手動刪除。

只擋新的連線還不夠：開始維護時，可能有工作正在進行（網頁正在儲存、背景檢查正在匯入、檔案寫到一半）。
所以每個會讀寫資料的工作都用 activity() 登記（data 旁邊的 .active 資料夾，一個程序一個檔案）。
hold() 的順序是：先建立鎖檔（之後不會有新工作開始），再等登記全部結束，才開始維護。
登記是在「建立登記之後才檢查鎖」，所以不論誰先誰後，都不會有工作在維護期間偷偷開始。
等太久就放棄維護並移除鎖，不會強行中斷別人的工作。已經結束的程序留下的登記不算（程序異常結束時會發生）。
只用 Python 內建模組。
"""
import json
import os
import secrets
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

_OWNED = {}  # 這個程序目前持有的鎖：{鎖檔路徑: (token, 執行緒)}。只有取得鎖的那個執行緒可以在維護期間讀寫


class MaintenanceLocked(Exception):
    pass


class MaintenanceBusy(MaintenanceLocked):
    """維護等不到既有工作結束，已經放棄（鎖已移除，資料沒有變動）。"""


DEFAULT_WAIT = 30  # 秒
_MUTEX = threading.Lock()
_COUNT = {}               # {登記資料夾: 這個程序裡正在進行的工作數}
_LOCAL = threading.local()  # 這個執行緒的工作層數（巢狀呼叫時只登記一次）


def active_dir(data_dir):
    data_dir = Path(data_dir)
    return data_dir.with_name(data_dir.name + ".active")


def _pid_alive(pid):
    """程序還在不在。Windows 不能用 os.kill(pid, 0)（那會真的結束程序），改用系統查詢。"""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            ok = k.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _depth(key):
    d = getattr(_LOCAL, "depth", None)
    if d is None:
        d = _LOCAL.depth = {}
    return d.setdefault(key, 0)


def _set_depth(key, n):
    _LOCAL.depth[key] = n


@contextmanager
def activity(data_dir, label="工作"):
    """登記一件會讀寫資料的工作。維護開始後就不能再開始新的工作（丟出 MaintenanceLocked）。
    已經在進行的工作（包含它後續的每一次連線）可以做完，維護會等它結束。"""
    key = str(active_dir(data_dir))
    depth = _depth(key)
    if depth > 0:  # 已經在登記中的工作，後續的連線不用再檢查鎖
        _set_depth(key, depth + 1)
        try:
            yield
        finally:
            _set_depth(key, _depth(key) - 1)
        return
    reg = Path(key) / f"{os.getpid()}.json"
    with _MUTEX:
        _COUNT[key] = _COUNT.get(key, 0) + 1
        if _COUNT[key] == 1:
            reg.parent.mkdir(parents=True, exist_ok=True)
            reg.write_text(json.dumps({"pid": os.getpid(), "label": label,
                                       "started_at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False),
                           encoding="utf-8")
    try:
        check(data_dir)  # 一定要在登記之後才檢查鎖
    except BaseException:
        _release(key, reg)
        raise
    _set_depth(key, 1)
    try:
        yield
    finally:
        _set_depth(key, 0)
        _release(key, reg)


def _release(key, reg):
    with _MUTEX:
        _COUNT[key] = _COUNT.get(key, 1) - 1
        if _COUNT[key] <= 0:
            _COUNT.pop(key, None)
            try:
                reg.unlink()
            except FileNotFoundError:
                pass


def procs_dir(data_dir):
    data_dir = Path(data_dir)
    return data_dir.with_name(data_dir.name + ".procs")


_PROCS = set()


def register_process(data_dir, label):
    """登記「這個程式正在開著」（網頁、新前端伺服器、背景檢查）。程式結束時自動移除。
    正式遷移與還原要求這些程式都先關閉，不只是暫時沒有工作：開著的程式可能還握著資料庫連線或正要寫檔。"""
    import atexit
    f = procs_dir(data_dir) / f"{os.getpid()}.json"
    if str(f) in _PROCS:
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"pid": os.getpid(), "label": label, "started_at": datetime.now().isoformat(timespec="seconds")},
                            ensure_ascii=False), encoding="utf-8")
    _PROCS.add(str(f))

    def _cleanup():
        try:
            f.unlink()
        except OSError:
            pass
    atexit.register(_cleanup)


def unregister_process(data_dir):
    f = procs_dir(data_dir) / f"{os.getpid()}.json"
    _PROCS.discard(str(f))
    try:
        f.unlink()
    except OSError:
        pass


def running_programs(data_dir):
    """還開著的組長小助理程式（不含自己、不含已經結束的）。"""
    folder = procs_dir(data_dir)
    out = []
    if not folder.exists():
        return out
    for f in folder.glob("*.json"):
        try:
            info = json.loads(f.read_text(encoding="utf-8"))
            pid = int(info.get("pid") or f.stem)
        except (ValueError, OSError):
            continue
        if pid == os.getpid():
            continue
        if not _pid_alive(pid):
            try:
                f.unlink()
            except OSError:
                pass
            continue
        out.append(info)
    return out


def busy(data_dir):
    """其他正在進行的工作（不含已經結束的程序、不含呼叫者自己這個執行緒正在做的）。"""
    folder = active_dir(data_dir)
    out = []
    if not folder.exists():
        return out
    for f in folder.glob("*.json"):
        try:
            info = json.loads(f.read_text(encoding="utf-8"))
            pid = int(info.get("pid") or f.stem)
        except (ValueError, OSError):
            continue  # 剛好寫到一半或剛被刪掉，下一輪再看
        if not _pid_alive(pid):
            try:
                f.unlink()  # 已經結束的程序留下的登記，不代表有工作在進行
            except OSError:
                pass
            continue
        if pid == os.getpid():
            with _MUTEX:
                others = _COUNT.get(str(folder), 0) - (1 if _depth(str(folder)) > 0 else 0)
            if others <= 0:
                continue
        out.append(info)
    return out


def lock_path(data_dir):
    data_dir = Path(data_dir)
    return data_dir.with_name(data_dir.name + ".maintenance.lock")


def status(data_dir):
    """回傳鎖檔內容（dict），沒有鎖回傳 None。"""
    p = lock_path(data_dir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"reason": "（鎖檔無法讀取）"}


def held_by_me(data_dir):
    p = lock_path(data_dir)
    owned = _OWNED.get(str(p))
    info = status(data_dir)
    return bool(owned and info and info.get("token") == owned[0] and owned[1] == threading.get_ident())


def check(data_dir):
    """資料庫要被使用前呼叫。被別的程序鎖住時拋出 MaintenanceLocked。"""
    info = status(data_dir)
    if info and not held_by_me(data_dir):
        raise MaintenanceLocked(
            f"資料正在維護中（{info.get('reason', '')}，開始於 {info.get('started_at', '未知')}），暫時不能使用。"
            f"如果確定沒有還原或遷移在進行，請手動刪除鎖檔：{lock_path(data_dir)}")


@contextmanager
def hold(data_dir, reason, wait=None, require_stopped=False):
    """取得維護鎖，並等既有工作全部結束才回傳。
    require_stopped=True（正式遷移、還原）：還要等網頁、新前端、背景檢查這些程式都關閉。
    已經有人持有鎖就失敗，不會搶。等超過 wait 秒就放棄（移除自己的鎖），丟出 MaintenanceBusy。"""
    p = lock_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(16)
    info = {"reason": reason, "pid": os.getpid(), "started_at": datetime.now().isoformat(timespec="seconds"),
            "token": token}
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        cur = status(data_dir) or {}
        raise MaintenanceLocked(f"已經有維護工作在進行（{cur.get('reason', '未知')}，開始於 {cur.get('started_at', '未知')}）。"
                                f"如果確定沒有，請手動刪除鎖檔：{p}") from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False)
    _OWNED[str(p)] = (token, threading.get_ident())
    wait = DEFAULT_WAIT if wait is None else wait
    try:
        end = time.monotonic() + wait
        while True:
            others = busy(data_dir)
            progs = running_programs(data_dir) if require_stopped else []
            if not others and not progs:
                break
            if time.monotonic() >= end:
                if others:
                    names = "、".join(f"{o.get('label', '工作')}（程式 {o.get('pid')}）" for o in others)
                    raise MaintenanceBusy(f"還有工作在進行：{names}。等了 {wait} 秒沒有結束，這次沒有開始維護，資料沒有變動。"
                                          "請等它做完或關閉程式後再試。")
                names = "、".join(f"{o.get('label', '程式')}（程式 {o.get('pid')}）" for o in progs)
                raise MaintenanceBusy(f"請先關閉這些程式：{names}。開著的程式可能還握著資料庫連線，"
                                      "為了安全，這次沒有開始，資料沒有變動。")
            time.sleep(0.2)
        yield info
    finally:
        _OWNED.pop(str(p), None)
        try:
            cur = status(data_dir)
            if cur and cur.get("token") == token:  # 只刪自己的鎖
                p.unlink()
        except FileNotFoundError:
            pass
