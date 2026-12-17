"""跨課程協調與寫作規則管理接進對話與 API（D5，M10-2）。

- 跨課程撞期：沿用舊版的判斷（crosscourse.clashes），只列建議。套用要經過統一確認（crosscourse.shift），
  只會把組員截止日往前移，不動老師的截止日。確認之後階段設定或任務截止日被改過就過期
- 寫作規則：組長或對話提出的規則先是「建議」，經過統一確認（rule.adopt）才生效，版本紀錄沿用規則版本
"""
from datetime import date

import db
import rulebook as rb
from core import confirmations
from core.tx import RuleViolation, StaleWrite, transaction


def clashes(today=None):
    import crosscourse
    today = today or date.fromisoformat(db.now()[:10])
    out = []
    for i, c in enumerate(crosscourse.clashes(today), 1):
        out.append({"id": i, "text": c["text"], "project_id": c.get("pid"), "stage": c.get("stage"), "add_days": c.get("add_days")})
    return {"today": today.isoformat(), "clashes": out, "note": "只是建議。套用只會把組員截止日往前移，不動老師的截止日，要你確認。"}


def _base(pid, stage):
    st = db.get_stage(pid, stage)
    return {"buffer_days": st["buffer_days"], "tasks": {str(t["id"]): t["rev"] for t in db.list_tasks(pid, stage)}}


def request_shift(clash_id, by="組長", today=None):
    c = next((x for x in clashes(today)["clashes"] if x["id"] == clash_id), None)
    if not c:
        raise RuleViolation("找不到這個撞期建議（可能已經不存在），請重新整理。")
    if not c["add_days"]:
        raise RuleViolation("這個建議只是提醒，沒有可以套用的調整。")
    return confirmations.request("crosscourse.shift", f"組員截止日提前 {c['add_days']} 天（專題 {c['project_id']} {c['stage']}）",
                                 {"project_id": c["project_id"], "stage": c["stage"], "add_days": c["add_days"],
                                  "base": _base(c["project_id"], c["stage"]), "text": c["text"]},
                                 project_id=c["project_id"], source_entry="任務頁",
                                 impact=["未到期的任務截止日依比例往前", "老師的截止日不變", c["text"]])


def _shift_check(p):
    if _base(p["project_id"], p["stage"]) != p["base"]:
        raise StaleWrite("確認之後階段設定或任務截止日有變動，請重新產生建議。")


def _shift_exec(p, by):
    import crosscourse
    with transaction() as c:
        confirmations.guard(c)
    crosscourse.apply_shift(p["project_id"], p["stage"], p["add_days"])
    return {"project_id": p["project_id"], "stage": p["stage"], "add_days": p["add_days"]}


def suggest_rule(content, project_id, layer="專題", form="全部", by="組長", reason=""):
    content = (content or "").strip()
    if not content or len(content) > 300:
        raise RuleViolation("規則內容要有 1 到 300 字。")
    if layer not in ("專題", "課程", "老師", "個人", "共用", "通用"):
        raise RuleViolation("規則層級不正確。")
    if form not in rb.FORMS and form != "全部":
        raise RuleViolation("作業形式不正確。")
    rid = rb.add_rule(content, layer, form, pid=project_id, origin="手動", status="建議", reason=reason)
    cid = confirmations.request("rule.adopt", f"採用寫作規則：{content[:40]}", {"rule_id": rid, "project_id": project_id},
                                project_id=project_id, source_entry="任務頁",
                                impact=["之後的審核、潤飾、任務包都會用這條規則", "可以針對專題關閉或回滾"])
    return {"rule_id": rid, "confirmation_id": cid}


def _adopt_check(p):
    r = rb.get_rule(p["rule_id"])
    if not r or r["status"] != "建議":
        raise StaleWrite("這條規則已經被處理或修改，請重新提出。")


def _adopt_exec(p, by):
    with transaction() as c:
        confirmations.guard(c)
    rb.update_rule(p["rule_id"], p["project_id"], status="採用")
    return {"rule_id": p["rule_id"], "status": "採用"}


confirmations.register("crosscourse.shift", label="套用跨課程調整", check=_shift_check, execute=_shift_exec,
                       done=lambda p, r: (db.get_stage(p["project_id"], p["stage"])["buffer_days"] or 7)
                       == (p["base"]["buffer_days"] or 7) + p["add_days"],
                       alternatives=["自己調整任務截止日", "先不調整"])
confirmations.register("rule.adopt", label="採用寫作規則", check=_adopt_check, execute=_adopt_exec,
                       done=lambda p, r: (rb.get_rule(p["rule_id"]) or {}).get("status") == "採用", idempotent=True,
                       alternatives=["修改規則內容後再提出", "不採用"])
