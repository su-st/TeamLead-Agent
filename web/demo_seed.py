"""展示模式的模擬資料。全部是虛構的（課程、題目、教師、成員都不對應任何真實課程或個人），只在展示模式的暫存資料夾裡建立。

涵蓋介面規格的幾種情況：
- 只有共同成果（T1 文獻回顧）：接收管道可以確認但還沒收到 → 顯示「尚未收到」，不代表沒開始
- 只有個別成果（T2 問卷設計）：一人已交、一人接收管道狀態不明 → 顯示「無法確認」，不認定尚未繳交
- 共同與個別成果都有（T3 期末報告）：共同成果已送審，等你確認（待處理）
- 已正式完成（T4 簡報大綱）：走過完整流程（模擬審核、引文核驗、組長確認）
- 工作紀錄來自不同來源：與你的對話（轉述）、組內討論紀錄（轉述，已授權匯入）、GitHub（模擬提交）、成果版本、Agent 執行紀錄
"""
import db
from core import acceptance, permissions, progress, records, review_flow


def _ids(pid):
    return {m["name"]: m["id"] for m in db.list_members(pid)}


def seed():
    db.init_db()
    permissions.grant("read:組內討論紀錄", by="展示資料", note="展示模式的模擬授權")
    permissions.grant("read:GitHub", by="展示資料", note="展示模式的模擬授權")

    pid = db.create_project("示範課程：專題實作", "示範題目：小組專題管理工具", "（虛構）授課教師", "小組", "", "期末",
                            {"期中": "2026-11-05", "期末": "2026-12-18"})
    db.replace_members(pid, [{"name": "我", "role": "組長", "consent": 1}, {"name": "甲同學", "role": "組員", "consent": 1},
                             {"name": "乙同學", "role": "組員", "consent": 1}, {"name": "丙同學", "role": "組員", "consent": 1},
                             {"name": "丁同學", "role": "組員", "consent": 1}])
    db.replace_goals(pid, "期末", [{"item": "說明要解決的問題與使用者", "criteria": "有明確情境", "source": "老師評分標準"},
                                  {"item": "展示可以運作的 Agent 流程", "criteria": "現場可操作", "source": "老師評分標準"},
                                  {"item": "分析效益與限制", "criteria": "有具體風險", "source": "老師評分標準"}], "已確認")
    db.replace_tasks(pid, "期末", [
        {"code": "T1", "name": "文獻回顧", "assignee": "甲同學、乙同學", "goal_refs": "G1", "due_date": "2026-12-12",
         "criteria": "- 整理至少三篇相關文獻\n- 說明現有工具的不足", "description": "兩人共同撰寫一份文獻回顧章節。"},
        {"code": "T2", "name": "問卷設計", "assignee": "丙同學、丁同學", "goal_refs": "G1", "due_date": "2026-12-14",
         "criteria": "- 每人設計一組題目\n- 題目對應研究問題", "description": "兩人各自負責一組題目，各交一份。"},
        {"code": "T3", "name": "期末報告", "assignee": "我、甲同學、乙同學", "goal_refs": "G2", "due_date": "2026-12-16",
         "criteria": "- 包含問題、設計、流程、示範、效益與限制、結論六個部分\n- 引用的數字有來源",
         "description": "共同完成報告，另外每人寫一段個人反思。"},
        {"code": "T4", "name": "簡報大綱", "assignee": "我", "goal_refs": "G2、G3", "due_date": "2026-12-10",
         "criteria": "- 大綱涵蓋老師要求的六個部分", "description": "依老師公布的報告要求整理簡報大綱。"},
    ], by="展示資料")
    m = _ids(pid)
    t = {x["code"]: x for x in db.list_tasks(pid, "期末")}
    db.execute("UPDATE task_assignees SET responsibility=? WHERE task_id=? AND member_id=?", ("第 2.1 節：相關研究", t["T1"]["id"], m["甲同學"]))
    db.execute("UPDATE task_assignees SET responsibility=? WHERE task_id=? AND member_id=?", ("第 2.2 節：現有工具比較", t["T1"]["id"], m["乙同學"]))
    db.execute("UPDATE task_assignees SET responsibility=? WHERE task_id=? AND member_id=?", ("A 組題目（使用習慣）", t["T2"]["id"], m["丙同學"]))
    db.execute("UPDATE task_assignees SET responsibility=? WHERE task_id=? AND member_id=?", ("B 組題目（滿意度）", t["T2"]["id"], m["丁同學"]))

    bid, problems = progress.propose(pid, "期末", [
        {"task_id": t["T1"]["id"], "weight": 3, "rationale": "需要閱讀與整理文獻（展示資料）"},
        {"task_id": t["T2"]["id"], "weight": 2, "rationale": "兩組題目設計（展示資料）"},
        {"task_id": t["T3"]["id"], "weight": 5, "rationale": "整合全部內容（展示資料）"},
        {"task_id": t["T4"]["id"], "weight": 1, "rationale": "依既有要求整理（展示資料）"}], proposed_by="主控Agent", reason="展示資料")
    progress.confirm(bid, confirmed_by="組長")

    # T1：只有共同成果，接收管道（共編文件）確認過，但還沒收到
    from core import deliverables
    d1 = deliverables.create(pid, "期末", "文獻回顧章節（共編文件）", [t["T1"]["id"]], kind="書面報告")
    db.execute("UPDATE deliverables SET channel='共編文件', channel_status='可以確認', channel_checked_at=? WHERE id=?", (db.now(), d1))
    records.add(pid, "甲同學在群組說相關研究已經寫了一半", "組內討論紀錄", task_id=t["T1"]["id"], member_id=m["甲同學"],
                source_label="專題群組（匯入的討論紀錄）", source_time="2026-12-11 21:40:00", evidence="轉述", recorded_by="主控Agent")
    records.add(pid, "你提到甲同學已經把初稿傳給你看過", "與你的對話", task_id=t["T1"]["id"], member_id=m["甲同學"],
                source_time="2026-12-12 10:05:00", evidence="轉述", recorded_by="主控Agent")

    # T2：只有個別成果。丙已交（另有 GitHub 提交紀錄），丁的接收管道狀態不明
    d2a = deliverables.create(pid, "期末", "A 組題目", [t["T2"]["id"]], kind="其他")
    d2b = deliverables.create(pid, "期末", "B 組題目", [t["T2"]["id"]], kind="其他")
    db.execute("UPDATE deliverables SET owner_member_id=?, channel='上傳', channel_status='可以確認', channel_checked_at=? WHERE id=?",
               (m["丙同學"], db.now(), d2a))
    db.execute("UPDATE deliverables SET owner_member_id=? WHERE id=?", (m["丁同學"], d2b))
    v = deliverables.add_version(d2a, "上傳", data="A 組題目：1. 你多久使用一次……（展示資料）".encode(), filename="A組題目.txt",
                                 author="丙同學")
    records.add(pid, "收到「A 組題目」第 1 版", "成果版本", task_id=t["T2"]["id"], member_id=m["丙同學"], kind="成果",
                source_ref=f"成果版本 {v}", evidence="已核驗", version_id=v, recorded_by="主控Agent")
    records.add(pid, "丙同學提交「新增 A 組題目」", "GitHub", task_id=t["T2"]["id"], member_id=m["丙同學"], kind="進展",
                source_label="專題程式庫（模擬）", source_ref="commit 3f2a9c1（模擬）", source_time="2026-12-13 15:20:00",
                evidence="已核驗", recorded_by="主控Agent")

    # T4：完整流程後正式完成
    jid = review_flow.submit(t["T4"]["id"], "簡報大綱", text="大綱涵蓋老師要求的六個部分：問題與使用者、Agent 設計、運作流程、"
                             "操作示範、效益與限制、結論。", author="我", owner_member_id=None, by="組長")
    d = review_flow.review_detail(jid)
    fixes = [{"result_id": i["result_id"], "result": "已達成", "reason": "我逐項檢查過大綱（展示資料）",
              "basis_note": "大綱第一行列出六個部分"} for i in d["items"] if i["result"] != "已達成"]
    review_flow.confirm(jid, corrections=fixes)

    # T3：共同成果送審，等你確認（會出現在待處理）。另有個人反思（個別成果）
    review_flow.submit(t["T3"]["id"], "期末報告.docx", text="本報告包含問題與使用者、Agent 設計、運作流程、操作示範、效益與限制、結論。"
                       "文中引用的使用率 62% 來自期中問卷。甲同學、乙同學與我共同撰寫。", author="我", by="組長")
    review_flow.submit(t["T3"]["id"], "個人反思（我）", text="這次擔任組長，最大的收穫是學會拆解工作。報告包含問題、設計、流程、示範、"
                       "效益與限制、結論六個部分。引用的數字來自期中問卷。", owner_member_id=m["我"], channel="對話定稿",
                       author="我", by="組長")

    # 第二個專題：還沒有進度基準 → 正式進度「尚未評估」
    p2 = db.create_project("示範課程：機器學習導論", "示範題目：資料分析期末專題", "（虛構）授課教師", "小組", "", "期末", {"期末": "2026-12-25"})
    db.replace_members(p2, [{"name": "我", "role": "組長", "consent": 1}, {"name": "戊同學", "role": "組員", "consent": 1}])
    db.replace_tasks(p2, "期末", [{"code": "T1", "name": "模型訓練", "assignee": "戊同學", "criteria": "AUC 達到 0.75"},
                                 {"code": "T2", "name": "結果分析", "assignee": "我", "criteria": "說明公平性指標"}])
    # 第三個專題：個人專題
    db.create_project("示範課程：文學與社會", "示範題目：期末書面報告", "（虛構）授課教師", "個人", "", "期末", {"期末": "2027-01-08"})
    return pid
