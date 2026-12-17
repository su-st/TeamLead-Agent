"""Windows 單一同步檔。只開指定路徑，不列舉目錄，不下載佔位檔。"""
import ctypes as ct
import hashlib
import os
import re
from contextlib import ExitStack
from ctypes import wintypes as w
from pathlib import Path

from core import folder_watch, local_vault
from core.tx import RuleViolation

LIMIT = 15 * 1024 * 1024


def roots(path):
    # 學校帳戶可能與個人 OneDrive 並存。
    known = [Path(os.environ[k]) for k in ("OneDrive","OneDriveCommercial","OneDriveConsumer") if os.getenv(k)]
    home = Path.home()
    if path.is_relative_to(home):
        top = path.relative_to(home).parts[0]
        if re.fullmatch(r"OneDrive(?: - .+)?", top, re.I):
            known.append(home / top)
    return known


def location(value):
    raw = value.strip().strip('"')
    if os.name != "nt" or not re.fullmatch(r'[a-zA-Z]:\\[^/:*?"<>|\x00-\x1f]+', raw):
        raise RuleViolation("請貼上檔案總管複製的本機完整路徑，不接受網路位址。")
    path = Path(raw)
    if (any(not x or x.endswith((" ", ".")) or Path(x).is_reserved() for x in raw[3:].split("\\"))
            or path.suffix.lower() != ".docx" or path.name.startswith(folder_watch.TEMP_PREFIX)
            or not any(r in path.parents and len(r.parts)>1 for r in roots(path))):
        raise RuleViolation("只接受本人 OneDrive 同步目錄下已下載的單一 .docx 文件。")
    return path


def protect(path, resource):
    return local_vault._crypt(str(path).encode(), resource.encode(), True).hex()


def restore(token, resource):
    return location(local_vault._crypt(bytes.fromhex(token), resource.encode(), False).decode())


class Attr(ct.Structure):
    _fields_ = [("flags", w.DWORD), ("tag", w.DWORD)]


def _api():
    k = ct.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    for name, restype, args in (
        ("CreateFileW", w.HANDLE, [w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]),
        ("GetDriveTypeW", w.UINT, [w.LPCWSTR]),
        ("GetFileInformationByHandleEx", w.BOOL,[w.HANDLE,ct.c_int,w.LPVOID,w.DWORD]),
        ("GetFinalPathNameByHandleW",w.DWORD,[w.HANDLE,w.LPWSTR,w.DWORD,w.DWORD]),
        ("CloseHandle", w.BOOL, [w.HANDLE])):
        fn=getattr(k,name)
        fn.restype,fn.argtypes=restype,args
    return k


def _open(k, stack, p, leaf, read=False):
    # 持有每層控制代碼且不允許刪除。OPEN_REPARSE_POINT 不跟隨最後元件。
    flags=0x00200000 | 0x00100000 | (0 if leaf else 0x02000000)
    handle=k.CreateFileW(str(p),0x80000000 if read else 0x80,1 if read else 3,None,3,flags,None)
    if handle in (None, w.HANDLE(-1).value):
        raise RuleViolation("文件或上層目錄無法開啟，請檢查同步及鎖定狀態。")
    stack.callback(k.CloseHandle,handle)
    attr=Attr()
    if not k.GetFileInformationByHandleEx(handle,9,ct.byref(attr),ct.sizeof(attr)):
        raise RuleViolation("無法確認檔案屬性。")
    if attr.flags & 0x400 and (attr.tag & folder_watch.CLOUD_TAG_MASK)!=folder_watch.CLOUD_TAG:
        raise RuleViolation("路徑包含連結或不支援的重解析點，已停止讀取。")
    if bool(attr.flags & 0x10)==leaf:
        raise RuleViolation("檔案類型不符。")
    if leaf and attr.flags & folder_watch.CLOUD_ONLY:
        raise RuleViolation("尚未完整同步，請在檔案總管選擇「永遠保留在此裝置上」。")
    buf=ct.create_unicode_buffer(32768)
    n=k.GetFinalPathNameByHandleW(handle,buf,len(buf),0)
    if not 0<n<len(buf) or buf.value.casefold()!=("\\\\?\\"+str(p)).casefold():
        raise RuleViolation("實際位置與指定路徑不同。")
    return handle


def single(path, expected=None, authorize=None):
    """授權前只檢查身分。實際讀取前再次核對路徑、檔案身分與有效授權。"""
    import msvcrt
    path=location(str(path))
    k=_api()
    if k.GetDriveTypeW(path.anchor)!=3:
        raise RuleViolation("只支援本機固定磁碟。")
    with ExitStack() as stack:
        for p in reversed(path.parents[:-1]):
            _open(k,stack,p,False)
        _open(k,stack,path,True)
        st=path.stat()
        identity=[st.st_dev,st.st_ino,st.st_ctime_ns]
        if not st.st_ino or st.st_nlink!=1 or not 0<st.st_size<=LIMIT:
            raise RuleViolation("只接受單一非硬連結、非空白、15 MB 以內的文件。")
        if expected is None:
            return identity
        if expected!=identity:
            raise RuleViolation("檔案身分已改變，請重新提出版本切換。")
        authorize()
        with ExitStack() as owner:
            handle=_open(k,owner,path,True,True)
            fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
            owner.pop_all()  # fd 取得控制代碼所有權
            with os.fdopen(fd,"rb") as f:
                before=os.fstat(fd)
                if not os.path.samestat(before,st) or before.st_nlink!=1:
                    raise RuleViolation("讀取前檔案已替換。")
                authorize()
                data=f.read(LIMIT+1)
                after=os.fstat(fd)
                if len(data)!=st.st_size or after.st_mtime_ns!=st.st_mtime_ns or after.st_nlink!=1:
                    raise RuleViolation("同步期間內容變動，稍後再試。")
    return data,st.st_mtime,hashlib.sha256(data).hexdigest()
