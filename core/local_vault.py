"""Windows user DPAPI only. No plaintext fallback, no arbitrary target/path API."""
import ctypes as ct
import json
import hashlib
import os
from pathlib import Path
import tempfile
import threading

from core import station
from core.tx import RuleViolation

_lock=threading.RLock()


class Blob(ct.Structure):
    _fields_=[("length",ct.c_uint32),("data",ct.c_void_p)]


def _crypt(data,context,encrypt):
    lib=ct.WinDLL("crypt32.dll",use_last_error=True,winmode=0x800)
    call=lib.CryptProtectData if encrypt else lib.CryptUnprotectData
    raw=ct.create_string_buffer(data)
    entropy=ct.create_string_buffer(context)
    src=Blob(len(data),ct.addressof(raw))
    salt=Blob(len(context),ct.addressof(entropy))
    out=Blob()
    try:
        if not call(ct.byref(src),None,ct.byref(salt),None,None,1,ct.byref(out)):
            raise OSError("DPAPI")
        return ct.string_at(out.data,out.length)
    finally:
        ct.memset(raw,0,len(raw))
        if out.data:
            ct.memset(out.data,0,out.length)
            ct.windll.kernel32.LocalFree(ct.c_void_p(out.data))


def _target(service):
    if os.name!="nt" or service not in ("Gemini","Moodle","OpenAI","Claude"):
        raise RuleViolation("此模式不支援安全保存。")
    from core import formal
    if not formal.enabled():
        station.require("Ollama" if service=="Moodle" else station._kind)
    base=Path(os.environ["LOCALAPPDATA"])
    if not base.is_absolute() or str(base).startswith("\\\\") or base.resolve()!=base:
        raise RuleViolation("請使用本機 Windows 帳戶資料夾。")
    name=hashlib.sha256(str(__import__("db").DATA_DIR.resolve() if formal.enabled() else station._folder).encode()).hexdigest()[:24]
    path=base/"TeamLead-Public-Vault"/(name+"-"+service+".dpapi")
    for item in (path.parent,path):
        if item.is_symlink() or (item.exists() and (item.lstat().st_file_attributes&1024 or
                item==path and (not item.is_file() or item.stat().st_nlink!=1))):
            raise RuleViolation("憑證儲存位置不安全。")
    return path


def access(service,operation="exists",value=None):
    if os.name!="nt" and operation=="exists": return False
    with _lock:
        tmp=None
        try:
            path=_target(service)
            if operation=="exists":
                return path.is_file()
            if operation=="forget":
                path.unlink(missing_ok=True)
                return
            if operation=="save":
                blob=_crypt(json.dumps(value).encode(),path.name.encode(),True)
                path.parent.mkdir(exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
                    tmp=Path(f.name)
                    f.write(blob)
                os.replace(tmp,path)
                return
            if operation=="read" and path.stat().st_size<=16384:
                return json.loads(_crypt(path.read_bytes(),path.name.encode(),False))
            raise ValueError()
        except (OSError,ValueError,KeyError,AttributeError):
            raise RuleViolation("Windows 憑證無法使用，請更新或移除。未使用明文備援。") from None
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)


def import_previous_gemini():
    from core import formal
    formal.require()
    with _lock:
        target=_target("Gemini")
        if target.exists(): raise RuleViolation("正式金鑰已存在，不覆蓋。")
        source_folder=Path(os.environ["LOCALAPPDATA"])/"TeamLead-Public-Test"
        name=hashlib.sha256(str(source_folder).encode()).hexdigest()[:24]+"-Gemini.dpapi"
        old=target.parent/name
        if old.is_symlink() or not old.is_file() or old.stat().st_nlink!=1 or getattr(old.lstat(),"st_file_attributes",0)&1024 or old.stat().st_size>16384:
            raise RuleViolation("找不到安全的原測試站金鑰。原資料未修改。")
        try: value=json.loads(_crypt(old.read_bytes(),old.name.encode(),False))
        except Exception: raise RuleViolation("無法解密舊金鑰，請使用原 Windows 帳戶。") from None
        access("Gemini","save",value)
