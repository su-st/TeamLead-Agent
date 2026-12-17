"""PR 自動送審（D5，M4-14）的對應規則與實際送審的前置條件。

- plan()：把 GitHub 的 PR 清單對應到任務（不寫入）。對應規則依序：PR 標題或分支名稱裡的任務代號（例如 T3、[T3]、t3-）、
  PR 標籤 task:T3。對應不到或對應到兩個以上任務的不猜，列在 unmatched
- 作者帳號屬於組員個人資料：只有在專題設定了帳號對應（members 的 github 帳號由組長填，這一版先用參數傳入）而且該組員同意時才顯示姓名
- submit()：D5 的單筆送審入口，保留相容，一律拒絕。D6a 起實際讀取與送審改由 core/github_read.sync 處理
  （要平台授權與實際連線授權都核准，同一個 PR 版本只送審一次）
"""
import re

import db
from core import integrations
from core.tx import RuleViolation

CODE = re.compile(r"(?<![A-Za-z0-9])\[?([Tt]\d{1,3})\]?(?![0-9])")


def plan(project_id, stage, pulls, account_map=None):
    """pulls：[{number, title, branch, labels, author}]。回傳 {matched:[{number, task_id, code, by}], unmatched:[{number, reason}]}。"""
    tasks = {t["code"].upper(): t for t in db.list_tasks(project_id, stage) if t["code"]}
    account_map = account_map or {}
    matched, unmatched = [], []
    for pr in pulls:
        codes = set()
        for field in (pr.get("title") or "", pr.get("branch") or ""):
            codes |= {m.upper() for m in CODE.findall(field)}
        for lb in pr.get("labels") or []:
            m = re.fullmatch(r"task:\s*([Tt]\d{1,3})", str(lb).strip())
            if m:
                codes.add(m.group(1).upper())
        codes = {c for c in codes if c in tasks}
        if len(codes) != 1:
            unmatched.append({"number": pr.get("number"), "reason": "找不到任務代號" if not codes else f"對應到多個任務：{'、'.join(sorted(codes))}"})
            continue
        code = codes.pop()
        who = account_map.get(pr.get("author"))
        matched.append({"number": pr.get("number"), "task_id": tasks[code]["id"], "code": code,
                        "author": who or "（帳號沒有對應到組員，不顯示）", "by": "標題、分支或標籤的任務代號"})
    return {"matched": matched, "unmatched": unmatched, "simulated": integrations.mode("GitHub") != "已授權",
            "note": "只是對應結果，沒有建立任何送審。"}


def submit(project_id, stage, pr_number):
    """實際送審：要讀 PR 的變更內容。這一版沒有實作實際連線，一律拒絕。"""
    if integrations.mode("GitHub") != "已授權":
        raise RuleViolation("GitHub 還沒有授權，不會讀取 PR，也不會建立送審。")
    integrations.real_call("GitHub", "pulls.files", {"number": pr_number})  # 會拒絕並說明
