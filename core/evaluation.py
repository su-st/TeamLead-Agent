"""成效評估事件與期中五項指標（定義版本 EVAL-2026-12-v1）。

事件由實際操作自動記錄（組長確認目標、預警、組長標記、回報漏報、退回），不需要另外填表。
每筆事件有編號、對象（種類＋編號＋版本）、發生時間、來源、資料類型。同一件事用去重鍵只記一次，
組長改變決定時新增一筆並指向被取代的那筆（保留更正歷程），計算時只用每個對象最新的一筆。

資料類型分開計算，不混在一起：
- 真實：實際使用，模型是真的呼叫
- 模擬：模擬模式（沒有呼叫模型）或展示資料產生的
- 控制：用控制時鐘或模擬日期做的檢查
- 歷史：事後從過去資料回溯整理

分母為 0 時標示「資料不足」，不給百分比。
"""
import json
import os

import db
from core.tx import transaction

DEFINITION = "EVAL-2026-12-v1"
DATA_TYPES = ("真實", "模擬", "控制", "歷史")
# 報告多一組「未知」：事件發生當下專題來源未確認（或沒有專題、或第 8 版以前記成真實沒有來源證據）。這些不算進真實成效
REPORT_TYPES = DATA_TYPES + ("未知",)
# 事件的類別：第 8 版起看 eval_class，之前的事件記成真實的當未知
CLASS_SQL = "COALESCE(e.eval_class, CASE WHEN e.data_type='真實' THEN '未知' ELSE e.data_type END)"

METRICS = {
    "理解一致": {"name": "理解一致率", "numerator": ["直接確認"], "denominator": ["直接確認", "修正後確認"],
               "定義": "組長不需修正直接確認的次數／有效理解確認總次數。未回覆不算接受。有任何修改、新增、移除目標，"
                     "或在確認前要求重新產生，都算修正後確認"},
    "風險預警": {"name": "風險預警率", "numerator": ["提前預警"], "denominator": ["提前預警", "未提前預警"],
               "定義": "截止至少兩天前已經預警的未準時任務數／實際未準時任務數。誤報另外記錄"},
    "檢查正確": {"name": "檢查正確性", "numerator": ["確認需修改"], "denominator": ["確認需修改", "誤判"],
               "定義": "組長確認需要修改的問題數／審核 Agent 標出的有效問題數（未達到、部分達到）。漏報另外記錄，"
                     "無法判斷與未決分列，不算進分母"},
    "建議採用": {"name": "修改建議採用率", "numerator": ["直接採納"], "denominator": ["直接採納", "調整後採用", "拒絕"],
               "定義": "組長不需調整直接採納的建議數／有效修改建議總數。調整後採用、拒絕、未決分開記錄，"
                     "被判為誤判的項目所附的建議不算有效建議"},
    "退回": {"name": "退回率", "numerator": ["因偏題或缺漏退回"], "denominator": ["因偏題或缺漏退回", "交件未退回"],
           "定義": "因偏題或缺漏被退回的任務數／已交成果的任務數。依任務去重，保留原因，不是修改次數"},
}


def current_type(simulated=False):
    if simulated:
        return "控制"
    from core import netguard
    if netguard.isolated():  # D6c：模擬、展示、隔離測試都是模擬，統一由 netguard 判斷
        return "模擬"
    import os
    if os.getenv("TEAMLEAD_UAT") or os.getenv("TEAMLEAD_COURSE_STATION"):
        return "控制"
    return "真實"


def record(metric, subject_kind, subject_id, outcome, *, project_id, source, data_type=None, subject_version=None,
           detail=None, dedup_key=None, occurred_at=None, conn=None):
    """記一筆事件。同一個對象已經有不同結果的事件時，新的一筆取代舊的（保留歷程）。
    去重鍵相同的事件只記一次，回傳原本的編號。"""
    from core import datasource
    with transaction(conn=conn) as c:
        # D6b：類別在發生當下決定並寫進事件（eval_class），之後專題來源改變也不會回頭改分類。
        # 明示的 data_type 只能降低可信程度，不能把控制、模擬、未知變成真實
        cls, rev, mode = datasource.resolve_class(c, project_id, requested=data_type)
        data_type = cls if cls in DATA_TYPES else mode  # 舊欄位只接受四種，未知時記執行模式（分類以 eval_class 為準）
        if dedup_key:
            row = c.execute("SELECT id FROM evaluation_events WHERE dedup_key=?", (dedup_key,)).fetchone()
            if row:
                return row[0]
        prev = c.execute(f"SELECT id, outcome FROM evaluation_events e WHERE metric=? AND subject_kind=? AND subject_id IS ?"
                         f" AND {CLASS_SQL}=? AND NOT EXISTS (SELECT 1 FROM evaluation_events x WHERE x.supersedes_id=e.id)"
                         " ORDER BY id DESC LIMIT 1", (metric, subject_kind, subject_id, cls)).fetchone()
        if prev and prev["outcome"] == outcome and not dedup_key:
            return prev["id"]
        return c.execute("INSERT INTO evaluation_events (metric, project_id, subject_kind, subject_id, subject_version, outcome,"
                         " data_type, source, detail, supersedes_id, dedup_key, occurred_at, recorded_at, eval_class, source_rev,"
                         " run_mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (metric, project_id, subject_kind, subject_id, subject_version, outcome, data_type, source,
                          json.dumps(detail, ensure_ascii=False) if isinstance(detail, (dict, list)) else detail,
                          prev["id"] if prev else None, dedup_key, occurred_at or db.now(), db.now(), cls, rev, mode)).lastrowid


def latest(metric, project_id=None, data_type="真實"):
    """每個對象最新、沒有被取代的事件。分類看事件發生當下記下的類別（eval_class），不看專題目前的來源。
    第 8 版以前沒有類別的事件：記成控制、模擬、歷史的照舊，記成真實的一律算未知（沒有當下來源證據）。
    取代關係只在同一個類別裡，不同來源的事件不會互相覆蓋。"""
    sql = (f"SELECT * FROM evaluation_events e WHERE metric=? AND {CLASS_SQL}=?"
           " AND NOT EXISTS (SELECT 1 FROM evaluation_events x WHERE x.supersedes_id=e.id)")
    args = [metric, data_type]
    if project_id:
        sql += " AND project_id=?"
        args.append(project_id)
    return db.query(sql + " ORDER BY id", tuple(args))


def compute(metric, project_id=None, data_type="真實"):
    """計算一項指標。回傳分子、分母、數值（分母為 0 時為 None 並標示資料不足）、各結果的次數與定義。"""
    m = METRICS[metric]
    rows = latest(metric, project_id, data_type)
    counts = {}
    for r in rows:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    if metric == "退回":  # 依任務去重：同一個任務退回多次只算一次
        returned = {r["subject_id"] for r in rows if r["outcome"] == "因偏題或缺漏退回"}
        submitted = {r["subject_id"] for r in rows if r["outcome"] in ("因偏題或缺漏退回", "交件未退回")}
        num, den = len(returned), len(submitted)
    else:
        num = sum(counts.get(k, 0) for k in m["numerator"])
        den = sum(counts.get(k, 0) for k in m["denominator"])
    return {"metric": metric, "name": m["name"], "definition_version": DEFINITION, "definition": m["定義"],
            "data_type": data_type, "numerator": num, "denominator": den,
            "value": round(num / den * 100, 1) if den else None, "status": "已計算" if den else "資料不足",
            "counts": counts, "events": len(rows), "project_id": project_id,
            "counts_as_real": data_type == "真實",
            "event_ids": [r["id"] for r in rows]}


def report(project_id=None):
    """五項指標，依資料類型分開。"""
    return {dt: [compute(k, project_id, dt) for k in METRICS] for dt in REPORT_TYPES}


# ---------- 由實際操作記錄的事件 ----------
def goal_confirmation(project_id, stage, by="組長", data_type=None):
    """組長確認目標時呼叫：和最近一次 Agent 產生的目標比較，判斷是直接確認還是修正後確認。"""
    goals = db.query("SELECT * FROM goals WHERE project_id=? AND stage=?", (project_id, stage))
    last_confirm = db.get_stage(project_id, stage)["goals_confirmed_at"] or ""
    agent_rounds, leader_edits = set(), 0
    for g in goals:
        for v in db.query("SELECT * FROM goal_versions WHERE goal_id=? ORDER BY version_no", (g["id"],)):
            if v["created_at"] <= last_confirm:
                continue
            if v["changed_by"] == "主控Agent":
                agent_rounds.add(v["created_at"][:16])
            elif v["status"] != "已確認" or v["version_no"] > 1:
                leader_edits += 1
        if g["source"] == "組長新增" and (g["created_at"] or "") > last_confirm:
            leader_edits += 1
        if g["removed_at"] and g["removed_at"] > last_confirm and g["source"] != "組長新增":
            leader_edits += 1
    if not agent_rounds and not leader_edits:
        return None  # 沒有 Agent 的理解可以比較，不算有效案例
    outcome = "修正後確認" if leader_edits or len(agent_rounds) > 1 else "直接確認"
    seq = db.query("SELECT COUNT(*) n FROM evaluation_events WHERE metric='理解一致' AND project_id=?", (project_id,))[0]["n"] + 1
    # 每次確認是一個獨立案例
    return record("理解一致", f"目標確認（{stage}）", seq, outcome, project_id=project_id, source=f"{by}確認{stage}目標",
                  data_type=data_type, subject_version=f"{stage}:{db.now()}",
                  detail={"stage": stage, "agent_rounds": len(agent_rounds), "leader_edits": leader_edits},
                  dedup_key=f"goal-confirm:{project_id}:{stage}:{db.now()}")


def review_item_marked(item, mark, project_id, data_type):
    """組長標記審核項目時呼叫。判斷正確性與建議採用是兩個不同的指標，分開記錄。"""
    issue = item["result"] in ("未達到", "部分達到")
    if issue:
        outcome = {"誤判": "誤判", "未決": "未決"}.get(mark, "確認需修改")
        record("檢查正確", "審核項目", item["id"], outcome, project_id=project_id, source="組長標記審核項目", data_type=data_type)
    if (item["suggestion"] or "").strip():
        outcome = {"採納": "直接採納", "調整後採用": "調整後採用", "拒絕": "拒絕", "未決": "未決", "誤判": "無效（誤判）"}[mark]
        record("建議採用", "審核建議", item["id"], outcome, project_id=project_id, source="組長標記審核項目", data_type=data_type)


def style_marked(style_id, mark, project_id, data_type):
    outcome = {"採納": "直接採納", "調整後採用": "調整後採用", "拒絕": "拒絕", "未決": "未決", "誤判": "無效（誤判）"}[mark]
    record("建議採用", "風格建議", style_id, outcome, project_id=project_id, source="組長標記風格建議", data_type=data_type)


def missed(missed_id, project_id, data_type):
    record("檢查正確", "漏報", missed_id, "漏報", project_id=project_id, source="組長回報漏報", data_type=data_type,
           dedup_key=f"missed:{missed_id}")


def task_submitted(task_id, project_id, data_type):
    """任務有交件：進入退回率的分母（同一個任務只記一次）。"""
    record("退回", "任務", task_id, "交件未退回", project_id=project_id, source="成果送審", data_type=data_type,
           dedup_key=f"submitted:{data_type}:{task_id}")


def task_returned(task_id, return_id, category, project_id, data_type):
    if category in ("偏題", "缺漏"):
        record("退回", "任務", task_id, "因偏題或缺漏退回", project_id=project_id, source="組長退回", data_type=data_type,
               detail={"return_id": return_id, "category": category}, dedup_key=f"return:{return_id}")
    else:
        record("退回", "其他原因退回", return_id, "其他原因退回", project_id=project_id, source="組長退回",
               data_type=data_type, dedup_key=f"return-other:{return_id}")


def warning_issued(task_id, project_id, due, as_of, simulated):
    """發出預警：記下提前幾天（之後任務真的未準時時，用來判斷是否至少提前兩天）。"""
    from datetime import date
    lead = (date.fromisoformat(str(due)) - date.fromisoformat(str(as_of))).days if due else None
    record("風險預警", "預警發出", task_id, "預警", project_id=project_id, source="進度預警",
           data_type=current_type(simulated), detail={"lead_days": lead, "as_of": str(as_of), "due": str(due)},
           dedup_key=f"warn:{current_type(simulated)}:{task_id}:{as_of}")


def overdue_check(project_id, stage, as_of, simulated=False):
    """截止日已過、沒有正式完成的任務：依是否至少提前兩天預警，記為提前預警或未提前預警。"""
    from core import acceptance
    dt = current_type(simulated)
    out = []
    for t in db.query("SELECT * FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL AND due_date IS NOT NULL"
                      " AND due_date < ?", (project_id, stage, str(as_of))):
        c = acceptance.active_completion(t["id"])
        if c and (c["confirmed_at"] or "")[:10] <= t["due_date"]:
            if db.query("SELECT 1 FROM evaluation_events WHERE metric='風險預警' AND subject_kind='預警發出' AND subject_id=?"
                        " AND data_type=?", (t["id"], dt)):  # 有預警但準時完成：記為誤報（不算進分母）
                out.append(record("風險預警", "任務", t["id"], "誤報", project_id=project_id, source="逾期檢查", data_type=dt,
                                  subject_version=t["due_date"], dedup_key=f"false-alarm:{dt}:{t['id']}:{t['due_date']}"))
            continue  # 準時完成
        warns = [json.loads(w["detail"] or "{}") for w in db.query(
            "SELECT detail FROM evaluation_events WHERE metric='風險預警' AND subject_kind='預警發出' AND subject_id=?"
            " AND data_type=?", (t["id"], dt))]
        early = any((w.get("lead_days") or 0) >= 2 for w in warns)
        out.append(record("風險預警", "任務", t["id"], "提前預警" if early else "未提前預警", project_id=project_id,
                          source="逾期檢查", data_type=dt, subject_version=t["due_date"],
                          detail={"warnings": len(warns), "max_lead_days": max([w.get("lead_days") or 0 for w in warns], default=None)},
                          dedup_key=f"overdue:{dt}:{t['id']}:{t['due_date']}"))
    return out
