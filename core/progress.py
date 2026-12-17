"""正式進度：P = 100% × Σ(b_i × c_i) / Σ b_i

- b_i：進度基準裡每個任務的權重。由 Agent 依實際工作提出、核驗後，組長一次確認。
- c_i：任務是否「正式完成」（1 或 0），只看 task_completions，不看自動判斷的狀態或檔案字數。
  被標記「需要重新核驗」的完成紀錄不計入，直到組長重新驗收確認。
- 沒有已確認的進度基準時，正式進度顯示「尚未評估」，不拿舊的輕中重硬算。

舊版的輕中重（tasks.workload）只當參考，提出基準時會一起列出。
"""
import json

import db
from core import completion
from core.tx import RuleViolation, StaleWrite, read, transaction

NOT_EVALUATED = "尚未評估"


def _stage_id(c, pid, stage):
    row = c.execute("SELECT id FROM stages WHERE project_id=? AND stage=?", (pid, stage)).fetchone()
    if not row:
        raise RuleViolation(f"找不到「{stage}」階段。")
    return row[0]


def legacy_reference(pid, stage):
    """舊版的輕中重，提出新權重時當參考。"""
    return [{"task_id": t["id"], "code": t["code"], "name": t["name"], "legacy_workload": t["workload"]}
            for t in db.list_tasks(pid, stage)]


def verify_items(c, pid, stage, items):
    """核驗權重方案：每個使用中的任務剛好一次、權重大於 0、有理由、沒有移除的任務、沒有同時列上層與子任務。
    回傳問題清單（空的代表通過）。"""
    problems = []
    active = {r["id"]: r for r in c.execute(
        "SELECT id, code, parent_task_id FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage))}
    seen = []
    for it in items:
        tid = it.get("task_id")
        if tid not in active:
            problems.append(f"任務 {tid} 不在這個階段的使用中任務裡。")
            continue
        seen.append(tid)
        try:
            w = float(it.get("weight"))
        except (TypeError, ValueError):
            w = 0
        if not w > 0:
            problems.append(f"{active[tid]['code'] or tid} 的權重必須大於 0。")
        if not str(it.get("rationale") or "").strip():
            problems.append(f"{active[tid]['code'] or tid} 沒有寫權重的理由。")
    dup = {t for t in seen if seen.count(t) > 1}
    for t in dup:
        problems.append(f"{active[t]['code'] or t} 出現不只一次。")
    parents = {active[t]["parent_task_id"] for t in seen if active[t]["parent_task_id"]}
    for t in seen:
        if t in parents:
            problems.append(f"{active[t]['code'] or t} 和它的子任務不能同時列入（會重複計算）。")
    # 有子任務的上層任務只算子任務，所以「全部任務都要列入」只檢查沒有子任務、或子任務都沒列入的任務
    children_of = {}
    for t, r in active.items():
        if r["parent_task_id"]:
            children_of.setdefault(r["parent_task_id"], []).append(t)
    for t in active:
        covered = t in seen or (t in children_of and all(ch in seen for ch in children_of[t]))
        if not covered and not (active[t]["parent_task_id"] in seen):
            problems.append(f"{active[t]['code'] or t} 沒有列入進度基準。")
    return problems


def propose(pid, stage, items, proposed_by, reason=""):
    """建立一份草稿基準（不會影響正式進度，要組長確認後才生效）。回傳 (基準 id, 核驗問題)。"""
    with transaction() as c:
        sid = _stage_id(c, pid, stage)
        problems = verify_items(c, pid, stage, items)
        legacy = {r["id"]: r["workload"] for r in c.execute("SELECT id, workload FROM tasks WHERE project_id=? AND stage=?",
                                                            (pid, stage))}
        no = (c.execute("SELECT MAX(version_no) FROM progress_baselines WHERE stage_id=?", (sid,)).fetchone()[0] or 0) + 1
        bid = c.execute("INSERT INTO progress_baselines (stage_id, version_no, status, proposed_by, reason, verify_report, created_at)"
                        " VALUES (?,?,'草稿',?,?,?,?)",
                        (sid, no, proposed_by, reason, json.dumps({"problems": problems}, ensure_ascii=False), db.now())).lastrowid
        if not problems:
            for it in items:
                c.execute("INSERT INTO baseline_items (baseline_id, task_id, weight, rationale, legacy_workload) VALUES (?,?,?,?,?)",
                          (bid, it["task_id"], float(it["weight"]), str(it["rationale"]).strip(), legacy.get(it["task_id"])))
        return bid, problems


def confirm(baseline_id, confirmed_by="組長", expected_rev=None):
    """組長確認基準。確認前重新核驗一次（草稿提出後任務可能又改了）。舊的已確認基準改成「已取代」。"""
    with transaction() as c:
        b = c.execute("SELECT b.*, s.project_id, s.stage FROM progress_baselines b JOIN stages s ON s.id=b.stage_id WHERE b.id=?",
                      (baseline_id,)).fetchone()
        if not b:
            raise RuleViolation("找不到這份進度基準。")
        if expected_rev is not None and b["rev"] != expected_rev:
            raise StaleWrite("這份進度基準剛剛被修改過，請重新載入後再確認。")
        if b["status"] != "草稿":
            raise RuleViolation("只有草稿可以確認。")
        items = [dict(r) for r in c.execute("SELECT task_id, weight, rationale FROM baseline_items WHERE baseline_id=?", (baseline_id,))]
        problems = verify_items(c, b["project_id"], b["stage"], items)
        if problems:
            raise RuleViolation("核驗沒有通過，不能確認：" + "".join(problems))
        c.execute("UPDATE progress_baselines SET status='已取代', superseded_at=?, rev=rev+1 WHERE stage_id=? AND status='已確認'",
                  (db.now(), b["stage_id"]))
        c.execute("UPDATE progress_baselines SET status='已確認', confirmed_by=?, confirmed_at=?, rev=rev+1 WHERE id=?",
                  (confirmed_by, db.now(), baseline_id))
        c.execute("INSERT INTO logs (project_id, stage, ts, actor, action, basis, result) VALUES (?,?,?,?,?,?,?)",
                  (b["project_id"], b["stage"], db.now(), confirmed_by, "確認進度基準", f"第 {b['version_no']} 版",
                   f"{len(items)} 個任務"))


def formal_progress(pid, stage, conn=None):
    """正式進度。沒有已確認的基準時回傳「尚未評估」。只讀資料，不寫入。

    回傳：{status, value(0~100 或 None), baseline_version, done, total, outdated(基準需要更新的原因), items}
    """
    if conn is not None:
        return _formal(conn, pid, stage)
    with read() as c:
        return _formal(c, pid, stage)


def _formal(c, pid, stage):
    sid = _stage_id(c, pid, stage)
    b = c.execute("SELECT * FROM progress_baselines WHERE stage_id=? AND status='已確認'", (sid,)).fetchone()
    if not b:
        n = c.execute("SELECT COUNT(*) FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage)).fetchone()[0]
        return {"status": NOT_EVALUATED, "value": None, "baseline_version": None, "done": None, "total": n,
                "outdated": [], "recheck": [], "items": []}
    rows = c.execute("SELECT i.task_id, i.weight, t.code, t.name, t.removed_at,"
                     " EXISTS (SELECT 1 FROM task_completions k WHERE k.task_id=i.task_id AND " + completion.valid_where("k") + ") AS done,"
                     " (SELECT k.stale_reason FROM task_completions k WHERE k.task_id=i.task_id AND " + completion.stale_where("k") + ") AS stale"
                     " FROM baseline_items i JOIN tasks t ON t.id=i.task_id WHERE i.baseline_id=?", (b["id"],)).fetchall()
    total_w = sum(r["weight"] for r in rows)
    done_w = sum(r["weight"] for r in rows if r["done"])
    in_base = {r["task_id"] for r in rows}
    outdated = [f"{r['code'] or r['task_id']} 已經移除" for r in rows if r["removed_at"]]
    recheck = [f"{r['code'] or r['task_id']}：{r['stale']}" for r in rows if r["stale"]]
    for t in c.execute("SELECT id, code FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage)):
        if t["id"] not in in_base:
            outdated.append(f"{t['code'] or t['id']} 是基準確認後新增的任務")
    return {"status": "已評估", "value": round(100 * done_w / total_w, 1) if total_w else None,
            "baseline_version": b["version_no"], "done": sum(1 for r in rows if r["done"]), "total": len(rows),
            "outdated": outdated, "recheck": recheck,
            "items": [{"task_id": r["task_id"], "code": r["code"], "name": r["name"], "weight": r["weight"],
                       "done": bool(r["done"]), "recheck": r["stale"]} for r in rows]}
