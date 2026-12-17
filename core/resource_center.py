"""Planning preferences only. No payment or connection rights."""
import ctypes
import subprocess
import csv
import json
import os
import time
import db
from core import roles
from core.tx import RuleViolation, StaleWrite, transaction

KEY="resource:planning:v1"
OPTIONS={"model":["Agent 自主選模型","本機優先","依指定任務"],
         "priority":["使用者優先","使用者優先，背景依截止排序"],
         "reserve":["動態預留","保留人工操作空間"],
         "review":["高風險獨立核驗","所有成果建議交叉核驗"],
         "local":["依本機負荷調整","高負荷時建議暫停"]}
CLOUD=("Gemini","Claude API","OpenAI API")
LIMITS=("每月","單次","任務","專題")


def _current(raw):
    return json.loads(raw) if raw else dict(rev=0,choices={k:v[0] for k,v in OPTIONS.items()},
        limits=dict.fromkeys(LIMITS,0),suggest=False,billing={})


def save(change):
    with transaction() as c:
        row=c.execute("SELECT value FROM meta WHERE key=?",(KEY,)).fetchone()
        policy=_current(row[0] if row else None)
        if type(change.get("rev"))!=int or change["rev"]!=policy["rev"]:
            raise StaleWrite("偏好已變更，請重開資源策略。")
        field=change.get("field")
        key=change.get("key")
        value=change.get("value")
        if set(change)!={"field","key","value","rev"} or not isinstance(key,str):
            raise RuleViolation("請核對修改項目。")
        if field=="choices" and value in OPTIONS.get(key,[]):
            policy[field][key]=value
        elif field=="billing" and key in CLOUD and value in ("未啟用計費","已啟用計費","未知"):
            policy[field][key]=dict(status=value,at=db.now())
        elif field=="limits" and key in LIMITS and type(value)==int and 0<=value<=1000000:
            policy[field][key]=value
        elif field=="suggest" and key=="" and type(value)==bool:
            policy[field]=value
        else:
            raise RuleViolation("不支援這項偏好或金額。")
        policy["rev"]+=1
        c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",(KEY,json.dumps(policy)))
    return policy


def _gpu():
    # Resolve the OS directory via Win32, never search PATH or the project.
    buf=ctypes.create_unicode_buffer(32768)
    if not 0<ctypes.windll.kernel32.GetSystemDirectoryW(buf,len(buf))<len(buf):
        return []
    # NVML needs the system program directories even when the station strips
    # the parent environment. Pass no account variables or model settings.
    env={"SystemRoot":os.path.dirname(buf.value),"PATH":buf.value}
    for key,folder in (("ProgramData",0x23),("ProgramFiles",0x26)):
        path=ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None,folder,None,0,path)==0:
            env[key]=path.value
    try:
        data=subprocess.check_output([os.path.join(buf.value,"nvidia-smi.exe"),
            "--query-gpu=name,utilization.gpu,memory.used,memory.total","--format=csv,noheader,nounits"],
            cwd=buf.value,env=env,timeout=6,creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,encoding="utf8")
        return [dict(name=name.strip(),load=int(load),used=int(used),total=int(total))
                for name,load,used,total in csv.reader(data.splitlines())]
    except (OSError,ValueError,subprocess.SubprocessError,csv.Error):
        return []


def machine():
    metrics={}
    if os.name=="nt":
        metrics["gpus"]=_gpu()
        mem=(ctypes.c_ulonglong*8)()
        mem[0]=64
        k=ctypes.windll.kernel32
        if k.GlobalMemoryStatusEx(mem):
            metrics.update(total=mem[1],free=mem[2])
        def sample():
            vals=[ctypes.c_ulonglong() for _ in range(3)]
            if k.GetSystemTimes(*(ctypes.byref(x) for x in vals)):
                return [x.value for x in vals]
        a=sample()
        time.sleep(.12)
        b=sample()
        if a and b:
            idle,kernel,user=[y-x for x,y in zip(a,b)]
            if 0<=idle<=kernel+user and kernel+user:
                metrics["cpu"]=round(100*(1-idle/(kernel+user)))
    return dict(metrics,at=db.now())


def console():
    rows=db.query("SELECT purpose,provider,model,mock,project_id,input_chars,output_chars,status,started_at "
                  "FROM model_calls ORDER BY id DESC LIMIT 200")
    return dict(policy=_current(db.get_meta(KEY)),options=OPTIONS,
        calls=[dict(x,role=roles.PURPOSES.get(x["purpose"],"其他")) for x in rows])
