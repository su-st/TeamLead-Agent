"""D6 成效評估：七項指標的完整定義與控制情境測試。

期中五項（由實際操作記錄事件，見 core/evaluation.py）：理解一致率、風險預警率、檢查正確性、修改建議採用率、退回率。
期末新增兩項（這裡計算）：
- 目標達成度：由資料庫目前狀態計算，不另外記事件
- 核驗偵錯率：用「已知植入錯誤」的控制情境測量程式核驗抓到幾個。真實使用時沒有正確答案，所以真實資料一律是資料不足，
  不推估

資料類型一律分開：真實（實際使用）、控制（植入已知答案的測試情境）、模擬（模擬模型或假資料）、歷史（過去作品回測）。
報告只能用真實資料描述實際成效，控制與模擬只能說明「方法在已知情境下是否正確」。
"""
import json

import db
from core import evaluation

DEFINITIONS = {
    **{k: {"name": v["name"], "definition": v["定義"], "numerator": "、".join(v["numerator"]), "denominator": "、".join(v["denominator"]),
           "source": "實際操作時記錄的事件（evaluation_events）", "data_types": list(evaluation.DATA_TYPES)}
       for k, v in evaluation.METRICS.items()},
    "目標達成度": {"name": "目標達成度（目標層級，補充呈現）", "definition": "某階段組長確認過的目標中，對應任務全部正式完成（組長確認完成）的目標數／組長確認過的目標數",
              "numerator": "對應任務全部正式完成的已確認目標", "denominator": "已確認目標（沒有對應任務的目標也算在分母，另外列出）",
              "source": "資料庫目前的目標、任務與正式完成紀錄，資料類型取自專題來源紀錄", "data_types": ["真實", "控制", "模擬", "歷史", "未知"],
              "limits": ["只看任務是否正式完成，不判斷成果品質", "目標沒有對應任務時算未達成，並列出讓組長補上對應"]},
    "任務目標達成度": {"name": "任務目標達成度（規格 v1.1 §10-1）", "definition": "通過的必要驗收標準數／適用的必要驗收標準總數。"
                                                                    "通過要在任務有效正式完成所用的成果版本上判斷為已達成",
                "numerator": "通過的必要（硬性）驗收標準", "denominator": "適用的必要驗收標準（不適用的不算）",
                "source": "驗收標準、驗收判斷、正式完成紀錄，資料類型取自專題來源紀錄", "data_types": ["真實", "控制", "模擬", "歷史", "未知"],
                "limits": ["無法判定不算通過", "不取代正式工作量進度", "任務沒有有效正式完成時，判斷再好也不算通過（另外列出）"]},
    "核驗偵錯率": {"name": "核驗偵錯率", "definition": "控制情境中程式核驗正確抓到的植入錯誤數／植入的錯誤總數。另外記錄沒有錯誤的對照組被誤報的次數",
              "numerator": "被正確抓到的植入錯誤", "denominator": "植入的錯誤總數", "source": "控制情境（植入已知錯誤）",
              "data_types": ["控制"], "limits": ["目前能檢查的種類：引用、跨文件數字、ipynb 輸出、成果完整性。表格內加總沒有核驗能力，照樣列出並算沒有偵測到",
                                               "真實使用沒有正確答案，真實資料一律資料不足，不推估"]},
}
for k in evaluation.METRICS:
    DEFINITIONS[k]["limits"] = {
        "理解一致": ["只看組長是否修改，不代表理解在所有細節都正確", "未回覆不算接受"],
        "風險預警": ["只看至少提前兩天，誤報另外記錄", "需要截止日已過才能判斷"],
        "檢查正確": ["無法判斷與未決不算分母", "漏報另外記錄，不在這個比率裡"],
        "建議採用": ["調整後採用不算直接採納", "誤判項目的建議不算有效建議"],
        "退回": ["依任務去重，不是修改次數", "只算偏題與缺漏，其他原因另外記錄"],
    }[k]


def goal_achievement(project_id, stage):
    """目標達成度。完成條件和正式進度共用（core.completion）：組長確認、沒有撤銷、不需要重新核驗。
    資料類型取自專題目前的來源紀錄（core.datasource），未知不算真實。完成當下的執行模式和專題來源不同（或第 7 版以前
    沒有記錄）的完成，不算進分子，另外列出，不混在一起。"""
    from core import completion, datasource
    from core.tx import read
    with read() as c:
        src = datasource.current(project_id, conn=c)
        goals = [dict(g) for g in c.execute("SELECT * FROM goals WHERE project_id=? AND stage=? AND removed_at IS NULL"
                                            " ORDER BY position, id", (project_id, stage))]
        tasks = [dict(t) for t in c.execute("SELECT id, code, goal_refs FROM tasks WHERE project_id=? AND stage=?"
                                            " AND removed_at IS NULL", (project_id, stage))]
        ids = [t["id"] for t in tasks]
        valid = completion.valid(c, ids)
        recheck = completion.needs_recheck(c, ids)
        stype = src["data_type"]
        mismatch = completion.source_check(c, valid, stype)
    rows, achieved, unlinked, excluded = [], 0, [], []
    for i, g in enumerate(goals, 1):
        if g["status"] != "已確認":
            continue
        code = f"G{i}"
        linked = [t for t in tasks if code in db.split_refs(t["goal_refs"] or "")]
        counted, other = [], []
        for t in linked:
            v = valid.get(t["id"])
            if not v:
                continue
            if not mismatch[t["id"]]:
                counted.append(t["code"])
            else:
                other.append(t["code"])
                excluded.append({"goal": code, "task": t["code"], "completion_source": v["source_class"] or "未記錄",
                                 "reasons": mismatch[t["id"]]})
        ok = bool(linked) and len(counted) == len(linked)
        achieved += ok
        if not linked:
            unlinked.append(code)
        rows.append({"code": code, "goal_id": g["id"], "tasks": [t["code"] for t in linked], "completed": counted,
                     "source_mismatch": other, "needs_recheck": [t["code"] for t in linked if t["id"] in recheck],
                     "achieved": ok})
    den = len(rows)
    if not den:
        status = "資料不足"
    elif stype == "未知":
        status = "來源未知"
    elif excluded:
        status = "來源混合"
    else:
        status = "已計算"
    limits = list(DEFINITIONS["目標達成度"]["limits"])
    if stype == "未知":
        limits.append("專題的資料來源未確認，結果只供參考，不算真實成效")
    if excluded:
        limits.append("有完成紀錄、成果版本或驗收判斷發生當下的來源和專題目前來源不同（或未記錄），沒有算進分子")
    return {"metric": "目標達成度", "project_id": project_id, "stage": stage, "numerator": achieved, "denominator": den,
            "value": round(achieved / den * 100, 1) if den else None, "status": status,
            "goals": rows, "unlinked_goals": unlinked, "excluded_completions": excluded,
            "data_type": stype, "source": src, "counts_as_real": stype == "真實" and status == "已計算",
            "completion_rule": "組長確認、沒有撤銷、不需要重新核驗（與正式進度相同）",
            "definition": DEFINITIONS["目標達成度"]["definition"], "limits": limits}


def criteria_achievement(project_id, stage):
    """任務目標達成度（規格 v1.1 §10-1 的定義）：通過的必要驗收標準數／適用的必要驗收標準總數。
    - 必要：強度是硬性的驗收標準（移除的不算）
    - 通過：在任務「有效正式完成」（與正式進度相同條件）所用的成果版本上，最新的判斷是已達成
    - 適用：最新判斷是「不適用」的不算進分母，另外列出
    - 無法判定不算通過，另外列出。任務還沒有有效正式完成的，判斷再好也不算通過（另外列出已達成但未正式完成的數量）
    不取代正式工作量進度。資料類型與目標達成度相同，取自專題來源紀錄。"""
    from core import completion, datasource
    from core.tx import read
    with read() as c:
        src = datasource.current(project_id, conn=c)
        tasks = {t["id"]: dict(t) for t in c.execute("SELECT id, code FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",
                                                     (project_id, stage))}
        valid = completion.valid(c, list(tasks))
        crits = [dict(r) for r in c.execute(
            "SELECT id, task_id, deliverable_id, content FROM acceptance_criteria WHERE removed_at IS NULL AND strength='硬性'"
            f" AND task_id IN ({','.join('?' * len(tasks)) or 'NULL'}) ORDER BY task_id, position", list(tasks))]
        vids = {tid: [r[0] for r in c.execute("SELECT version_id FROM completion_versions WHERE completion_id=?", (v["completion_id"],))]
                for tid, v in valid.items()}
        latest = {}
        for r in c.execute("SELECT criterion_id, version_id, result FROM acceptance_results WHERE superseded_at IS NULL"
                           " ORDER BY id"):
            latest[(r["criterion_id"], r["version_id"])] = r["result"]
        any_ok = {r[0] for r in c.execute("SELECT DISTINCT criterion_id FROM acceptance_results WHERE superseded_at IS NULL"
                                          " AND result='已達成'")}
        mismatch = completion.source_check(c, valid, src["data_type"])
    passed, applicable, not_applicable, undetermined, waiting, rows, excluded = 0, 0, [], [], [], [], []
    for cr in crits:
        code = tasks[cr["task_id"]]["code"]
        results = [latest.get((cr["id"], v)) for v in vids.get(cr["task_id"], [])]
        results = [x for x in results if x]
        if "不適用" in results and not ({"已達成", "未達成", "無法判定"} & set(results)):
            not_applicable.append({"task": code, "criterion": cr["content"]})
            continue
        applicable += 1
        ok = cr["task_id"] in valid and bool(results) and all(x == "已達成" for x in results if x != "不適用")
        if ok and mismatch.get(cr["task_id"]):  # D6b：判斷再好，來源不符就不算（Codex 反例：模擬完成後把專題改成真實）
            ok = False
            excluded.append({"task": code, "criterion": cr["content"], "reasons": mismatch[cr["task_id"]]})
        passed += ok
        if not ok and "無法判定" in results:
            undetermined.append({"task": code, "criterion": cr["content"]})
        if not ok and cr["task_id"] not in valid and cr["id"] in any_ok:
            waiting.append({"task": code, "criterion": cr["content"]})
        rows.append({"task": code, "criterion": cr["content"], "passed": ok})
    stype = src["data_type"]
    status = ("資料不足" if not applicable else "來源未知" if stype == "未知" else "來源混合" if excluded else "已計算")
    limits = list(DEFINITIONS["任務目標達成度"]["limits"])
    if excluded:
        limits.append("有驗收標準的完成、成果版本或判斷發生當下的來源和專題目前來源不同（或未記錄），沒有算進分子")
    return {"metric": "任務目標達成度", "project_id": project_id, "stage": stage, "numerator": passed, "denominator": applicable,
            "value": round(passed / applicable * 100, 1) if applicable else None, "status": status, "data_type": stype,
            "source": src, "excluded": excluded, "excluded_count": len(excluded),
            "counts_as_real": stype == "真實" and status == "已計算", "criteria": rows, "not_applicable": not_applicable,
            "undetermined": undetermined, "passed_but_not_formally_completed": waiting,
            "definition": DEFINITIONS["任務目標達成度"]["definition"], "limits": limits}


# ---------- 核驗偵錯率的控制實驗（core/control_cases.py） ----------
def run_control(project_id=None, task_id=None):
    """跑控制實驗。每個案例建立自己的控制專題（資料來源標為控制），不使用傳入的專題（保留參數為了相容 D5b 的呼叫）。
    回傳 core.control_cases.run() 的結果，另外帶上和 D5b 相同的欄位名稱。"""
    from core import control_cases
    out = control_cases.run()
    d = out["detection"]
    return {"metric": "核驗偵錯率", **out, "numerator": d["numerator"], "denominator": d["denominator"], "value": d["value"],
            "false_alarms": out["false_alarm"]["numerator"], "controls": out["false_alarm"]["denominator"],
            "definition": DEFINITIONS["核驗偵錯率"]["definition"]}


# 規格 v1.1 §10-1 其他新增指標：保留在設計裡，標示目前的實作狀態，不因為這次只列七項而刪除
SPEC_OTHER = {
    "使用者時間減少率": "未實作：需要比較基準（純人工、一般 AI 輔助）的人工投入時間，要你提供或同意記錄，不監控未授權的行為",
    "人工介入次數": "部分資料已有：統一確認、標記、更正、退回都有紀錄，必要與不必要的區分與彙整尚未實作",
    "重複工作率": "未實作：計數單位要先定義（例如同一版本重複審核、重複送審），去重機制已有紀錄可用",
    "工作接續成功率": "控制測試已有（工作中斷接續、確認租約接手、串流中斷不重複呼叫），尚未彙整成指標",
    "記憶檢索正確性": "未實作：需要獨立案例與參考答案",
    "規則適用正確性": "未實作：需要含同老師不同課、不同學期、例外、過期規則的測例",
    "Skills 使用正確性": "未實作：Skill 品質評估需要真實模型，目前一律未評估",
    "能力改善成效": "未實作：需要改善前後同標準的比較",
    "問題復發率": "未實作",
    "資源使用效率": "部分資料已有：模型呼叫紀錄有字數與時間，費用與品質對照尚未實作",
}


def detection_rate_real():
    return {"metric": "核驗偵錯率", "data_type": "真實", "numerator": None, "denominator": None, "value": None, "status": "資料不足",
            "reason": "真實使用沒有已知的正確答案，不推估"}


def design():
    """給報告與 API 用的完整定義（定義、分子、分母、資料來源、資料類型、限制）。"""
    return {"definition_version": evaluation.DEFINITION + "+D6a", "metrics": DEFINITIONS, "spec_other_metrics": SPEC_OTHER,
            "rules": ["真實、控制、模擬、歷史分開計算與呈現", "分母為 0 時是資料不足，不顯示 0%", "不以模擬或控制結果描述實際使用成效"]}


def report(project_id=None, stage=None):
    out = {"design": design(), "five": evaluation.report(project_id), "detection_rate": {"真實": detection_rate_real()}}
    if project_id and stage:
        out["goal_achievement"] = goal_achievement(project_id, stage)
        out["criteria_achievement"] = criteria_achievement(project_id, stage)
    return json.loads(json.dumps(out, ensure_ascii=False, default=str))
