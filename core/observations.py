"""Non-official paired observations. Persist only measures, flags and fingerprints."""
import json
import math
import re

import db
from core import datasource
from core.tx import RuleViolation, StaleWrite, read, transaction

NAMES = ("使用者時間減少率","人工介入次數","重複工作率","工作接續成功率","記憶檢索正確性",
         "規則適用正確性","Skills 使用正確性","能力改善成效","問題復發率","資源使用效率")
SOURCES = ("未知","控制","模擬","歷史","真實待核實")
UNITS = ("千 token","模型呼叫","秒","費用（同幣別）")
LIMIT = 500


def _validate(r):
    if not isinstance(r,dict) or set(r)!={"metric","case","proof","source","x","y","unit","flag"}:
        raise RuleViolation("紀錄欄位不符。")
    if any(not isinstance(r[k],str) or not re.fullmatch("[a-f0-9]{64}",r[k]) for k in ("case","proof")):
        raise RuleViolation("請使用案例與證據指紋。")
    i,x,y=r["metric"],r["x"],r["y"]
    if type(i)!=int or i not in range(10) or r["source"] not in SOURCES:
        raise RuleViolation("指標或來源錯誤。")
    if any(type(n) not in (float,int) or not 0<=n<=10**12 for n in (x,y)):
        raise RuleViolation("數字超出範圍。")
    unit,flag=r["unit"],r["flag"]
    if unit not in (UNITS if i==9 else ("",)) or flag not in (
            ("實際","估計") if i==9 else ("必要","不必要") if i==1 else ("",)):
        raise RuleViolation("單位或分類錯誤。")
    if i not in (0,7) and (int(y)!=y or ((i!=9 or unit=="模型呼叫") and int(x)!=x)):
        raise RuleViolation("件數必須為整數。")
    if i==7:
        if max(x,y)>100:
            raise RuleViolation("評分不可超過一百。")
        value,suffix=y-x," 分差"
    else:
        if not x or (i not in (0,1,9) and y>x):
            raise RuleViolation("分母或件數錯誤。")
        if i in (1,9):
            value,suffix=y/x," 次／件" if i==1 else " 件／"+unit
        else:
            value,suffix=100*((x-y) if i==0 else y)/x,"%"
    if not math.isfinite(value):
        raise RuleViolation("無法計算。")
    return dict(r,name=NAMES[i],result=f"{value:.2f}"+suffix)


def _load(c,pid,stage):
    st=c.execute("SELECT id FROM stages WHERE project_id=? AND stage=?",(pid,stage)).fetchone()
    if not st:
        raise RuleViolation("找不到專題階段。")
    key=f"observations:v1:{pid}:{st[0]}"
    item=c.execute("SELECT value FROM meta WHERE key=?",(key,)).fetchone()
    return key,json.loads(item[0]) if item else dict(rev=0,records=[])


def _signals(c,pid):
    # Never infer human effort, actual tokens or acceptance from an event count.
    signals={}
    for key,table,where in (
            ("工作","jobs","1"),("有重試的工作","jobs","attempts>1"),
            ("已決定確認","confirmations","status IN ('拒絕','已執行')"),
            ("模擬成功呼叫","model_calls","mock=1 AND status='成功'"),
            ("非模擬成功呼叫","model_calls","mock=0 AND status='成功'")):
        n,last=c.execute(f"SELECT count(*),max(id) FROM {table} WHERE project_id=? AND {where}",(pid,)).fetchone()
        signals[key]=dict(count=n,last_id=last)
    return signals


def overview(pid,stage):
    with read() as c:
        _,saved=_load(c,pid,stage)
        return dict(saved,official=False,source_rev=datasource.current(pid,conn=c)["rev"],
                    signals=_signals(c,pid),limit=LIMIT)


def save(pid,stage,rev,source_rev,records):
    if type(rev)!=int or type(source_rev) not in (int,type(None)) or not isinstance(records,list) or not 1<=len(records)<=50:
        raise RuleViolation("缺少版本或一次超過五十筆。")
    batch=[_validate(row) for row in records]
    with transaction() as c:
        key,saved=_load(c,pid,stage)
        cls,current,mode=datasource.resolve_class(c,pid)
        if saved["rev"]!=rev or current!=source_rev:
            raise StaleWrite("紀錄或專題來源已改變，請先查閱最新紀錄。")
        if len(saved["records"])+len(batch)>LIMIT:
            raise RuleViolation("已達本階段五百筆上限。")
        seen={(r["metric"],r["case"],r["source"]) for r in saved["records"]}
        now=db.now()
        signals=_signals(c,pid)
        for r in batch:
            identity=(r["metric"],r["case"],r["source"])
            if identity in seen:
                raise StaleWrite("同一案例與來源已存，整批未寫入。")
            seen.add(identity)
            saved["records"].append(dict(r,recorded=now,source_rev=current,project_class=cls,
                                         environment=mode,official=False,signals=signals))
        saved["rev"]+=1
        c.execute("INSERT INTO meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key,json.dumps(saved,ensure_ascii=False)))
        return dict(rev=saved["rev"],added=len(batch),official=False)
