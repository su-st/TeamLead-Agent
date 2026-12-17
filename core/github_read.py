"""GitHub 唯讀讀取與 PR 自動送審（D6a）。

- 只讀組長加入專題讀取範圍的儲存庫（project_links），只做 GET，不修改儲存庫、不提交、不合併、不推送
- PR 依標題、分支或標籤的任務代號對應任務（core/pr_intake.plan）。只有剛好對應到一個任務的 PR 才送審，
  對應不到或對應到多個任務的記下原因，不猜
- 同一個 PR 的同一個版本（head sha）只處理一次（external_intake 的唯一鍵），重複讀取不會重複建立送審。
  PR 有新的提交時是新版本，會再送審一次（成果多一個版本）
- 不保存作者帳號（組員個人資料），送審內容是變更的檔案清單與差異
- 模擬（假傳輸）時一樣走完流程，紀錄標示模擬
"""
import db
from core import connectors, integrations, pr_intake, review_flow
from core.tx import RuleViolation, transaction

MAX_PATCH = 4000      # 每個檔案的差異最多保留的字數
MAX_FILES = 50


def _summary(repo, pr, files):
    lines = [f"GitHub PR #{pr['number']}：{pr.get('title') or ''}", f"儲存庫：{repo}，分支：{(pr.get('head') or {}).get('ref') or ''}",
             f"版本（head）：{(pr.get('head') or {}).get('sha') or ''}", "", "變更的檔案："]
    for f in files[:MAX_FILES]:
        lines.append(f"- {f.get('filename')}（{f.get('status')}，+{f.get('additions', 0)} −{f.get('deletions', 0)}）")
    if len(files) > MAX_FILES:
        lines.append(f"（另外還有 {len(files) - MAX_FILES} 個檔案沒有列出）")
    for f in files[:MAX_FILES]:
        patch = f.get("patch") or ""
        if patch:
            lines += ["", f"＝＝ {f.get('filename')} ＝＝", patch[:MAX_PATCH] + ("\n（差異太長，後面省略）" if len(patch) > MAX_PATCH else "")]
    return "\n".join(lines)


def sync(link_id, fake=None, by="GitHub 讀取"):
    """讀取開啟中的 PR，對應任務並送審。回傳每個 PR 的處理結果。"""
    lk = connectors.link(link_id)
    if lk["platform"] != "GitHub":
        raise RuleViolation("這個讀取範圍不是 GitHub。")
    stage = lk["stage"] or db.get_project(lk["project_id"])["current_stage"]
    t = connectors.transport("GitHub", fake)
    repo = lk["target"]
    try:
        pulls = t.get(f"/repos/{repo}/pulls", {"state": "open", "per_page": 30}) or []
    except ConnectionError as e:
        connectors.record("GitHub", "讀取", {"ok": False, "reason": str(e), "link_id": link_id}, simulated=t.simulated)
        raise RuleViolation(f"讀不到 GitHub：{e}") from None
    prs = [{"number": p["number"], "title": p.get("title"), "branch": (p.get("head") or {}).get("ref"),
            "labels": [x.get("name") for x in p.get("labels") or []], "sha": (p.get("head") or {}).get("sha") or ""} for p in pulls]
    plan = pr_intake.plan(lk["project_id"], stage, prs)
    matched = {m["number"]: m for m in plan["matched"]}
    unmatched = {u["number"]: u for u in plan["unmatched"]}
    out = []
    for pr, raw in zip(prs, pulls):
        key, ver = f"pr:{pr['number']}", pr["sha"] or "unknown"
        if db.query("SELECT 1 FROM external_intake WHERE link_id=? AND item_key=? AND item_version=?", (link_id, key, ver)):
            out.append({"number": pr["number"], "state": "已處理過", "note": "同一個版本已經處理過，不重複送審"})
            continue
        if pr["number"] in unmatched:
            reason = unmatched[pr["number"]]["reason"]
            state = "多個可能任務" if "多個" in reason else "對應不到"
            _intake(link_id, key, ver, pr["title"], state, None, None, reason, t.simulated)
            out.append({"number": pr["number"], "state": state, "note": reason})
            continue
        m = matched[pr["number"]]
        files = t.get(f"/repos/{repo}/pulls/{pr['number']}/files", {"per_page": 100}) or []
        if not _claim(link_id, key, ver, pr["title"], m["task_id"], t.simulated):
            out.append({"number": pr["number"], "state": "已處理過", "note": "另一個程序已經在處理"})
            continue
        try:
            jid = review_flow.submit(m["task_id"], f"GitHub PR #{pr['number']}", text=_summary(repo, raw, files), channel="GitHub",
                                     by=by)
        except Exception:
            with transaction() as c:  # 送審沒有建立：放掉占用，下次讀取可以重試
                c.execute("DELETE FROM external_intake WHERE link_id=? AND item_key=? AND item_version=? AND job_id IS NULL",
                          (link_id, key, ver))
            raise
        with transaction() as c:
            c.execute("UPDATE external_intake SET state='已送審', job_id=? WHERE link_id=? AND item_key=? AND item_version=?",
                      (jid, link_id, key, ver))
        out.append({"number": pr["number"], "state": "已送審", "task": m["code"], "job_id": jid})
    connectors.record("GitHub", "讀取", {"ok": True, "link_id": link_id, "pulls": len(prs),
                                        "submitted": sum(1 for x in out if x["state"] == "已送審")}, simulated=t.simulated)
    return {"link_id": link_id, "repo": repo, "simulated": t.simulated, "results": out,
            "note": "只讀取，不修改儲存庫。對應不到或對應到多個任務的 PR 沒有送審，請在 PR 標題或分支加上任務代號（例如 T3）"}


def _intake(link_id, key, ver, title, state, task_id, job_id, note, simulated):
    with transaction() as c:
        c.execute("INSERT OR IGNORE INTO external_intake (link_id, item_key, item_version, title, state, task_id, job_id, note, simulated,"
                  " seen_at) VALUES (?,?,?,?,?,?,?,?,?,?)", (link_id, key, ver, (title or "")[:200], state, task_id, job_id, note,
                                                             int(simulated), db.now()))


def _claim(link_id, key, ver, title, task_id, simulated):
    """先占用這個 PR 版本（唯一鍵），占到的才送審。兩個程序同時讀取時只有一個會送審。"""
    with transaction() as c:
        cur = c.execute("INSERT OR IGNORE INTO external_intake (link_id, item_key, item_version, title, state, task_id, simulated, seen_at)"
                        " VALUES (?,?,?,?,'待組長確認',?,?,?)", (link_id, key, ver, (title or "")[:200], task_id, int(simulated), db.now()))
        return cur.rowcount == 1


def ready():
    return {"platform": "GitHub", "mode": integrations.mode("GitHub"), "real": connectors.real_allowed("GitHub")}
