"""專題文件的路徑：資料庫只存「相對於資料資料夾」的路徑，讀寫前一律檢查不會跑出資料資料夾。

為什麼：舊版存完整路徑（例如 C:\\example\\app\\data\\projects\\1\\期中\\a.pdf）。
把資料複製到別處測試時，副本裡的紀錄仍指向原本的檔案，一寫入就改到正式文件。
改成相對路徑後，資料夾整個搬走也能用，副本只會讀寫副本自己的檔案。
"""
import re
from pathlib import Path, PurePosixPath, PureWindowsPath


class PathError(Exception):
    """路徑不安全或不在資料資料夾內。訊息可以直接顯示給組長。"""


class OutsideDataDir(PathError):
    pass


class FileMissing(PathError, FileNotFoundError):
    pass


_WIN_ABS = re.compile(r"^[A-Za-z]:[\\/]|^\\\\")


def looks_absolute(stored: str) -> bool:
    """不論在 Windows 或 Linux，都能認出兩種系統的完整路徑。"""
    s = str(stored or "")
    return bool(_WIN_ABS.match(s)) or s.startswith("/") or s.startswith("\\")


def _parts(stored: str):
    s = str(stored)
    return PureWindowsPath(s).parts if (_WIN_ABS.match(s) or "\\" in s) else PurePosixPath(s).parts


def to_stored(path, data_dir) -> str:
    """把資料資料夾裡的實際路徑轉成要存進資料庫的相對路徑（一律用 / 分隔）。"""
    base = Path(data_dir).resolve()
    p = Path(path).resolve()
    try:
        rel = p.relative_to(base)
    except ValueError:
        raise OutsideDataDir(f"檔案不在資料資料夾內，不能記錄：{p.name}") from None
    return rel.as_posix()


def check_relative(stored: str) -> PurePosixPath:
    s = str(stored or "").strip()
    if not s:
        raise PathError("沒有記錄檔案位置。")
    if looks_absolute(s) or ":" in s:
        raise OutsideDataDir("這筆紀錄用的是舊版的完整路徑。")
    rel = PurePosixPath(s.replace("\\", "/"))
    if any(part in ("..", "") for part in rel.parts) or rel.parts[0] == ".":
        raise OutsideDataDir("檔案位置含有「..」，可能會跑出資料資料夾，已停止。")
    return rel


def resolve(stored: str, data_dir, must_exist=True) -> Path:
    """把資料庫裡的路徑轉成實際位置。任何會跑出資料資料夾的路徑都拒絕，不猜測、不改寫。

    舊版的完整路徑：只有在剛好位於目前的資料資料夾內時才接受（原本的位置照常使用），
    在別的資料夾就拒絕。這樣測試副本不會讀寫到正式文件。
    """
    base = Path(data_dir).resolve()
    s = str(stored or "")
    if looks_absolute(s):
        p = Path(s)
        if not p.is_absolute():  # 在 Linux 上看到 Windows 路徑，一定不在目前的資料夾
            raise OutsideDataDir("這筆紀錄指向另一台電腦或另一個資料夾的檔案，為了不讀寫到別處的檔案，已停止。"
                                 "請用 tools/migrate.py 升級資料庫，把路徑改成相對路徑。")
        p = p.resolve()
    else:
        p = (base / check_relative(s)).resolve()  # resolve 會展開捷徑（symlink），跳出去也會被抓到
    if p != base and base not in p.parents:
        raise OutsideDataDir("這筆紀錄指向資料資料夾以外的檔案，為了不讀寫到別處的檔案，已停止。")
    if must_exist and not p.is_file():
        raise FileMissing(f"找不到檔案「{p.name}」。可能被移動或刪除了，請重新上傳。")
    return p


def map_legacy(stored: str, project_id: int, data_dir):
    """遷移用：把舊版完整路徑轉成相對路徑。回傳 (相對路徑或 None, 無法轉換的原因)。

    只接受能可靠對應的情況：路徑裡剛好有一段「projects/<這個專題的編號>/…」，
    而且轉換後的檔案確實存在於資料資料夾。其他情況一律不轉、不猜，交給組長確認。
    """
    s = str(stored or "")
    if not s:
        return None, "沒有記錄檔案位置"
    if not looks_absolute(s):
        try:
            rel = check_relative(s)
        except PathError as e:
            return None, str(e)
        return (rel.as_posix(), "") if (Path(data_dir) / rel).is_file() else (None, "檔案不存在")
    parts = list(_parts(s))
    hits = [i for i in range(len(parts) - 2) if parts[i] == "projects" and parts[i + 1] == str(project_id)]
    if not hits:
        return None, "路徑裡找不到這個專題的資料夾（projects/專題編號）"
    if len(hits) > 1:
        return None, "路徑裡有多段 projects/專題編號，無法判斷"
    rest = parts[hits[0]:]
    if any(x in ("..", ".") for x in rest):
        return None, "路徑含有「..」"
    rel = PurePosixPath(*rest)
    if not (Path(data_dir) / rel).is_file():
        return None, "檔案不存在"
    return rel.as_posix(), ""
