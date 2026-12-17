"""進度追蹤：依期中企畫書的規則，定時讀取交件資料夾，判斷進度並向組長預警。

- 檢查頻率：距離截止超過 7 天每 3 天一次（晚上 10 點），3 到 7 天每天一次（晚上 10 點），
  2 天以內每天兩次（中午 12 點、晚上 10 點）。
- 預警條件：任務期間過半仍空白、連續 3 天沒有編輯（最後一週 2 天）、截止前 2 天仍有完成標準沒做到。
- 預警只通知組長，附上擬好的提醒訊息，由組長決定要不要轉給組員。Agent 不直接聯絡組員。
- 編輯紀錄只是進度線索，觸發預警不代表組員沒有做事。
這個模組只用程式判斷，不呼叫模型，不花額度。
"""
import os
import threading
import hashlib
import io
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import db
import planning as pl
import review_tools as rt
from file_reader import read_text

DEFAULT_RULES = {"half_empty": True, "idle_days": 3, "idle_days_last_week": 2, "pre_due_days": 2}
RULE_LABELS = {"half_empty": "任務期間過半仍空白就預警", "idle_days": "連續幾天沒有編輯就預警",
               "idle_days_last_week": "最後一週改成連續幾天", "pre_due_days": "截止前幾天檢查完成標準"}
STATUSES = ["未開始", "進行中", "待檢查", "修改中", "完成"]
CODE_TYPES = ("數據分析", "模型訓練", "系統開發")
BLANK_CHARS = 50  # 少於這個字數視為空白
NOTE = "編輯與提交紀錄只是進度線索，觸發預警不代表組員沒有做事，可能只是還沒把成果放進資料夾。"


def rules(stage_row):
    try:
        return {**DEFAULT_RULES, **json.loads(stage_row["progress_rules"] or "{}")}
    except (json.JSONDecodeError, TypeError, KeyError):
        return dict(DEFAULT_RULES)


# ---------- 檢查頻率（期中企畫書的表） ----------
def frequency(deadline, day):
    """回傳 (說明, 這一天要檢查的時刻)。"""
    left = (deadline - day).days
    if left < 0:
        return "已過截止日，不再檢查", []
    if left > 7:
        return "距離截止超過 7 天：每 3 天一次，晚上 10 點", [22]
    if left >= 3:
        return "距離截止 3 到 7 天：每天一次，晚上 10 點", [22]
    return "距離截止 2 天以內：每天兩次，中午 12 點與晚上 10 點", [12, 22]


def _slots(deadline, day, anchor):
    label, hours = frequency(deadline, day)
    if (deadline - day).days > 7 and (day - anchor).days % 3 != 0:
        return []
    return [datetime.combine(day, datetime.min.time()) + timedelta(hours=h) for h in hours]


def due_now(stage_row, now=None):
    """現在是否該檢查：最近一個應檢查的時刻晚於上次檢查時間。"""
    now = now or datetime.now()
    if not stage_row["deadline"] or not stage_row["tasks_confirmed_at"] or stage_row["completed_at"]:
        return False
    deadline = date.fromisoformat(stage_row["deadline"])
    anchor = datetime.fromisoformat(stage_row["tasks_confirmed_at"]).date()
    last = datetime.fromisoformat(stage_row["progress_checked_at"]) if stage_row["progress_checked_at"] else None
    for back in range(0, 5):
        day = now.date() - timedelta(days=back)
        for slot in sorted(_slots(deadline, day, anchor), reverse=True):
            if slot <= now:
                return last is None or last < slot
    return False


def next_check(stage_row, now=None):
    now = now or datetime.now()
    if not stage_row["deadline"] or not stage_row["tasks_confirmed_at"]:
        return None
    deadline = date.fromisoformat(stage_row["deadline"])
    anchor = datetime.fromisoformat(stage_row["tasks_confirmed_at"]).date()
    for ahead in range(0, 10):
        day = now.date() + timedelta(days=ahead)
        for slot in _slots(deadline, day, anchor):
            if slot > now:
                return slot
    return None


# ---------- 讀取交件資料夾 ----------
def _file_meta(f, data):
    """檔案最後修改的時間與檔案屬性記錄的修改者。Word 檔讀文件內的紀錄，其他檔案用檔案修改時間。
    修改者只是檔案屬性，可能是幫忙存檔的人，不當作作者或工作量的證據。"""
    when, who = datetime.fromtimestamp(f.stat().st_mtime), ""
    if f.suffix.lower() == ".docx":
        try:
            from docx import Document
            cp = Document(io.BytesIO(data)).core_properties
            who = cp.last_modified_by or ""
            if who.lower() in ("un-named", "python-docx", "unknown"):
                who = ""
            if cp.modified:
                when = cp.modified.replace(tzinfo=None) + timedelta(hours=8)  # Word 存的是 UTC，換成台灣時間
        except Exception:
            pass
    return when, who


def _files(root):
    root = Path(root)
    for f in sorted(root.rglob("*")) if root.is_dir() else []:
        if f.is_file() and f.suffix.lower() in rt.SUPPORTED and not f.name.startswith(("~$", ".")):
            yield f


def collect(p, tasks, lines, stage=None):
    """讀交件資料夾，整理每個任務目前的檔案、字數、內容指紋與最後編輯。"""
    out = {t["code"]: {"files": [], "chars": 0, "sha": "", "modified": "", "editor": "", "has_ipynb": False} for t in tasks}
    texts = {t["code"]: [] for t in tasks}
    if os.getenv("TEAMLEAD_FORMAL") == "1":
        # 不以舊版路徑繞過 OneDrive 暫停限制。選檔並非完整目錄，不能推論目錄空白。
        from core import tracked_files, shared_word
        target = p["current_stage"] if stage is None else stage
        tracked_files.snapshot(p["id"], target, tasks, out)
        if stage is not None:
            shared_word.apply(p["id"], target, tasks, out)
        return out, "僅依站內版本、選檔及已授權共編文件，未掃描外部資料夾"
    root = Path(p["submit_folder"] or "")
    if not p["submit_folder"] or not root.is_dir():
        return out, "還沒設定交件資料夾，或找不到資料夾"
    by_folder = {rt.safe_name(ln["name"]): ln["name"] for ln in lines}
    for f in _files(root):
        rel = f.relative_to(root).as_posix()
        top = rel.split("/")[0] if "/" in rel else ""
        data = f.read_bytes()
        when, who = _file_meta(f, data)
        try:
            if top == rt.WHOLE_REPORT and f.suffix.lower() == ".docx":
                chunks = rt.chunk(f.name, data)
                mapping, _ = rt.map_report(chunks, tasks)
                parts = {code: "\n".join(chunks[i]["text"] for i in idx) for code, idx in mapping.items()}
            elif top in by_folder:
                text = read_text(f.name, data)
                parts = {code: text for code in rt.guess_tasks(f.name, by_folder[top], tasks)}
            else:
                continue
        except Exception as e:  # 讀不到的檔案不算進度，並通知組長（同一個檔案內容只通知一次）
            from core import ingest
            ingest.notify_unreadable(p["id"], rel, f"folder:{hashlib.sha256(data).hexdigest()}", type(e).__name__)
            continue
        for code, text in parts.items():
            if code not in out:
                continue
            o = out[code]
            o["files"].append(rel)
            o["chars"] += len("".join(text.split()))
            o["has_ipynb"] |= f.suffix.lower() == ".ipynb"
            texts[code].append(text)
            if not o["modified"] or when.isoformat() > o["modified"]:
                o["modified"], o["editor"] = when.isoformat(timespec="minutes"), who
    for code, ts in texts.items():
        out[code]["sha"] = hashlib.sha256("\n".join(ts).encode("utf-8")).hexdigest()[:16] if ts else ""
    return out, ""


# ---------- 判斷 ----------
def _windows(stage_row, tasks):
    """每個任務的開始日與截止日。開始日是前一個階段的截止日，第一個階段從確認分工那天開始。"""
    phases = pl.load_list(stage_row, "phases")
    start0 = datetime.fromisoformat(stage_row["tasks_confirmed_at"]).date() if stage_row["tasks_confirmed_at"] else date.today()
    deadline = date.fromisoformat(stage_row["deadline"]) if stage_row["deadline"] else None
    phase_due, prev, phase_start = {}, start0, {}
    for ph in phases:
        due = max((date.fromisoformat(t["due_date"]) for t in tasks if t["phase"] == ph["name"] and t["due_date"]),
                  default=date.fromisoformat(ph["due"]) if ph.get("due") else deadline)
        phase_start[ph["name"]], phase_due[ph["name"]] = prev, due
        prev = due or prev
    out = {}
    for t in tasks:
        due = date.fromisoformat(t["due_date"]) if t["due_date"] else phase_due.get(t["phase"], deadline)
        out[t["code"]] = (phase_start.get(t["phase"], start0), due)
    return out


def _last_change(code, history, current):
    """內容最後一次改變的日期：比對歷次檢查的內容指紋。"""
    seq = [(s["as_of"], json.loads(s["data"]).get(code, {}).get("sha", "")) for s in history] + [current]
    last, prev = None, None
    for as_of, sha in seq:
        if prev is not None and sha != prev:
            last = as_of
        prev = sha
    return date.fromisoformat(last) if last else None


def _latest_review(pid, stage, code):
    """這個任務最新一份成果的審核結果與狀態。"""
    for s in db.list_submissions(pid, stage):  # 由新到舊
        if code in db.split_refs(s["task_codes"]) and s["source"] != "製作Agent":
            return s, json.loads(s["review"] or "{}").get(code, {}).get("items", [])
    return None, []


def auto_status(pid, stage, t, info):
    """任務的自動狀態。「完成」只看新核心的正式完成（經正式驗收與組長確認），舊版審核全部達到只算待檢查（F1）。"""
    if t.get("id") and _formally_done(t["id"]):
        return "完成"
    cs = core_state(t["id"]) if t.get("id") else {"submitted": False}
    if cs["submitted"]:
        return "修改中" if cs["unmet"] and not cs["pending"] else "待檢查"
    sub, items = _latest_review(pid, stage, t["code"])
    adopted = any(s["source"] == "製作Agent" and s["status"] == "已採用" and t["code"] in db.split_refs(s["task_codes"])
                  for s in db.list_submissions(pid, stage))
    if adopted or (items and all(it["結果"] == "達到" and it.get("mark") != "漏判" for it in items)):
        return "待檢查"
    if items and any(it.get("mark") in ("已採納", "漏判") for it in items):
        return "修改中"
    if sub:
        return "待檢查"
    if info["chars"] >= BLANK_CHARS or info["files"]:
        return "進行中"
    return "未開始"


def core_state(task_id):
    """新核心的交件與驗收狀態（D2：預警改讀新核心，不誤催已經交件的成員）。
    回傳 {submitted, last_at, unmet, pending}：unmet 是最新版本還沒有「已達成」的必要標準，還沒審核完時為 None。"""
    from core import acceptance
    vs = db.query("SELECT v.id, v.created_at FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id=v.deliverable_id"
                  " JOIN deliverables d ON d.id=v.deliverable_id WHERE dt.task_id=? AND d.status<>'已取消' ORDER BY v.id DESC",
                  (task_id,))
    if not vs:
        return {"submitted": False, "last_at": None, "unmet": None, "pending": False}
    latest = vs[0]
    pending = bool(db.query("SELECT 1 FROM jobs WHERE json_extract(payload,'$.version_id')=? AND status IN ('待執行','執行中','等待確認')",
                            (latest["id"],)))
    reviewed = db.query("SELECT 1 FROM reviews WHERE version_id=? AND status='完成'", (latest["id"],))
    unmet = None
    if reviewed:
        ok = {r["criterion_id"] for r in acceptance.effective_results(task_id, latest["id"]) if r["result"] == "已達成"}
        unmet = [c["content"] for c in acceptance.list_criteria(task_id) if c["strength"] != "偏好" and c["id"] not in ok]
    return {"submitted": True, "last_at": datetime.fromisoformat(latest["created_at"]).date(), "unmet": unmet, "pending": pending}


def _formally_done(task_id):
    from core import acceptance
    c = acceptance.active_completion(task_id)
    return bool(c) and not c.get("stale_at")


def _unmet(pid, stage, t, info):
    """截止前還沒做到的完成標準。"""
    cs = core_state(t["id"]) if t.get("id") else {"submitted": False}
    if cs["submitted"]:  # 新核心有交件：只列出審核後還沒達成的必要標準，還在審核或等組長確認時不催
        return [] if cs["unmet"] is None or cs["pending"] else cs["unmet"]
    sub, items = _latest_review(pid, stage, t["code"])
    out = []
    if t["task_type"] in CODE_TYPES and not info["has_ipynb"]:
        out.append("尚未上傳執行後的 ipynb")
    if not sub:
        if info.get("shared_unknown"):
            out.append("共編文件暫時無法判定，尚無正式交件紀錄")
        elif info.get("sections") and info.get("section_empty"):
            out.append("對應章節仍是空白，尚無正式交件紀錄")
        else:
            out.append("已發現檔案，尚無正式交件紀錄" if info.get("observations") or info.get("sections") else "還沒有交件，或還沒放進交件資料夾")
    else:
        out += [it.get("標準", "") for it in items if it["結果"] != "達到" or it.get("mark") == "漏判"]
    return [x for x in out if x]


def draft_message(t, cond, due, line, unmet=(), days=0):
    """擬好給組員的提醒訊息，語氣以關心和確認為主，由組長決定要不要傳。"""
    name = (t["assignee"] or "").split(db.SEP)[0] or "你"
    due_s = pl.fmt_date(due)
    if cond == "過半仍空白":
        return (f"{name} 你好，想確認一下「{t['name']}」目前的進度。到 {due_s} 的時間已經過一半了，交件資料夾裡還看不到內容。"
                f"如果已經在做、只是還沒放上來，記得放進「{line}」子資料夾。有遇到困難也可以跟我說，我們一起想辦法。")
    if cond == "連續沒有編輯":
        return (f"{name} 你好，「{t['name']}」這 {days} 天好像沒有更新，想確認一下進度還順利嗎？"
                f"如果有卡住的地方可以跟我說。截止日是 {due_s}。")
    items = "、".join(unmet[:4]) + ("等" if len(unmet) > 4 else "")
    when = "今天就要截止" if days == 0 else f"再 {days} 天就要截止"
    return (f"{name} 你好，「{t['name']}」{when}（{due_s}），目前還有這幾項要完成：{items}。"
            f"完成後放進「{line}」子資料夾就好，有問題隨時跟我說。")


def evaluate(pid, stage, as_of, current, history, simulated=False, folder_ok=True):
    """依三個預警條件判斷，回傳新的預警（同一任務同一條件還沒處理的，不重複產生）。"""
    st_row = db.get_stage(pid, stage)
    r = rules(st_row)
    tasks = db.list_tasks(pid, stage)
    win = _windows(st_row, tasks)
    deadline = date.fromisoformat(st_row["deadline"]) if st_row["deadline"] else None
    open_keys = {(w["task_code"], w["cond"]) for w in db.list_warnings(pid, stage, status="未處理")
                 if bool(w["simulated"]) == simulated}
    new = []
    for t in tasks:
        status = t["status"] if t["status_manual"] else auto_status(pid, stage, t, current[t["code"]])
        if status == "完成" or not t["assignee"]:
            continue
        start, due = win[t["code"]]
        if not due or as_of < start or as_of > due:
            continue
        info = current[t["code"]]
        cs = core_state(t["id"])
        blank = info["chars"] < BLANK_CHARS and not info["files"] and not cs["submitted"]
        found = []
        half = start + (due - start) / 2
        if info.get("sections"):
            blank = info["section_empty"] and not cs["submitted"] and not info.get("observations")
        if not folder_ok and not info.get("sections"):
            pass  # 沒有交件資料夾就看不到組員的進度，只用交件與審核紀錄判斷截止前的完成標準
        elif r["half_empty"] and blank and as_of >= half:
            place = "對應章節" if info.get("sections") else "交件資料夾"
            found.append(("過半仍空白", f"任務期間 {pl.fmt_date(start)} 到 {pl.fmt_date(due)}，已經過一半，{place}仍是空白", 0, []))
        if (folder_ok or info.get("sections")) and not found:
            changed = _last_change(t["code"], history, (as_of.isoformat(), info["sha"]))
            modified = datetime.fromisoformat(info["modified"]).date() if info["modified"] else None
            if info.get("sections"):
                # 文件最後修改時間不能歸屬於每一章。按章節內容首次觀察或變更日計算。
                changed, modified = date.fromisoformat(info["section_date"]), None
            last = max([d for d in (changed, modified, start, cs["last_at"]) if d and d <= as_of], default=start)
            limit = r["idle_days_last_week"] if deadline and (deadline - as_of).days <= 7 else r["idle_days"]
            idle = (as_of - last).days
            if idle >= limit:
                # 檔案記錄的最後修改者只是檔案屬性，不能證明誰寫了內容或誰沒有工作（S4）
                who = f"（檔案屬性記錄的最後修改者是 {info['editor']}，不一定是實際作者）" if info["editor"] else ""
                detail = (f"對應章節已 {idle} 天未觀察到內容變更或提交，不能據此判定個人貢獻。"
                          if info.get("sections") else f"從 {pl.fmt_date(last)} 到現在已經 {idle} 天沒有編輯或提交{who}")
                found.append(("連續沒有編輯", detail, idle, []))
        left = (due - as_of).days
        if 0 <= left <= r["pre_due_days"]:
            unmet = _unmet(pid, stage, t, info)
            if unmet:
                when = "今天截止" if left == 0 else f"再 {left} 天截止"
                found.append(("截止前仍未完成", f"{when}，還有 {len(unmet)} 項沒完成：" + "、".join(unmet[:4]), left, unmet))
        if any(c[0] == "截止前仍未完成" for c in found):
            found = [c for c in found if c[0] == "截止前仍未完成"]  # 快截止時只發最急的那一則，避免同一任務一次收到好幾則
        for cond, detail, days, unmet in found:
            if (t["code"], cond) in open_keys:
                continue
            if info.get("sections") or info.get("shared_unknown"):
                message = f"「{t['name']}」截止日為 {pl.fmt_date(due)}。{detail}。請協助確認共編章節與交件狀態。"
            else:
                message = draft_message(t, cond, due, t["line"] or "", unmet, days)
            new.append({"task": t, "cond": cond, "detail": detail, "message": message})
    return new


check_lock = threading.RLock()


def run_check(pid, stage, as_of=None, simulated=False, send=True):
    # 手動與定時檢查共用鎖，避免同時讀到尚未寫入的預警。
    with check_lock:
        return _run_check(pid, stage, as_of, simulated, send)


def _run_check(pid, stage, as_of, simulated, send):
    """檢查一次進度：讀資料夾、記錄、判斷、更新任務狀態、存預警、通知組長。回傳結果摘要。"""
    as_of = as_of or date.today()
    p, st_row = db.get_project(pid), db.get_stage(pid, stage)
    tasks = db.list_tasks(pid, stage)
    lines = pl.load_list(st_row, "lines")
    current, problem = collect(p, tasks, lines, None if simulated else stage)
    history = [s for s in db.list_snapshots(pid, stage, simulated=None) if s["as_of"] <= as_of.isoformat()]
    new = evaluate(pid, stage, as_of, current, history, simulated, folder_ok=not problem)
    db.add_snapshot(pid, stage, as_of.isoformat(), current, simulated)
    for t in tasks:  # 自動更新任務狀態，組長手動設定的不覆蓋
        if not t["status_manual"] and not current[t["code"]].get("shared_unknown"):
            s = auto_status(pid, stage, t, current[t["code"]])
            if s != t["status"]:
                db.update_task(t["id"], status=s)
    channel = "沒有新的預警"
    onsite = os.getenv("TEAMLEAD_FORMAL") == "1" and not simulated
    if new and (send or onsite):  # D2：預警先成為事件，再經通知引擎發送（授權檢查、去重、發送紀錄、送出與已處理分開）
        from core import events, notifications
        body = "\n\n".join(f"{w['task']['assignee']}｜{w['task']['code']} {w['task']['name']}\n{w['cond']}：{w['detail']}\n"
                           f"可以傳給組員的訊息：\n{w['message']}" for w in new)
        title = f"{p['course']}{stage}：{len(new)} 項進度預警" + ("（模擬日期 " + as_of.isoformat() + "）" if simulated else "")
        key = f"warn:{pid}:{stage}:{as_of.isoformat()}:{int(simulated)}:" + ",".join(sorted(f"{w['task']['code']}-{w['cond']}" for w in new))
        if onsite:
            # 通知中心沿用既有通道的略過紀錄，絕不進入外送佇列。
            from core.tx import transaction
            with transaction() as c:
                eid = events.emit(title, "進度預警", project_id=pid, needs_action=True,
                                  detail=body + "\n\n" + NOTE, dedup_key=key, conn=c)
                c.execute("INSERT INTO notifications(event_id,channel,status,dedup_key,last_error,created_at) "
                          "VALUES (?, 'Windows', '略過', ?, '僅限站內通知，外部通知停用', ?) "
                          "ON CONFLICT(dedup_key) DO NOTHING", (eid, f"event:{eid}:Windows", db.now()))
            channel = "站內通知"
        else:
            eid = events.emit(title, "進度預警", project_id=pid, needs_action=True, detail=body + "\n\n" + NOTE, dedup_key=key)
            nid = notifications.enqueue(eid)
            channel = f"{db.query('SELECT channel FROM notifications WHERE id=?', (nid,))[0]['channel']}：{notifications.deliver(nid)}"
    from core import evaluation
    for w in new:
        evaluation.warning_issued(w["task"]["id"], pid, _windows(st_row, tasks)[w["task"]["code"]][1], as_of, simulated)
    evaluation.overdue_check(pid, stage, as_of, simulated)
    for w in new:
        db.add_warning(project_id=pid, stage=stage, task_code=w["task"]["code"], cond=w["cond"], detail=w["detail"],
                       message=w["message"], as_of=as_of.isoformat(), simulated=int(simulated),
                       notified_by=channel if send or onsite else "還沒通知")
    if not simulated:
        db.update_stage(pid, stage, progress_checked_at=datetime.now().isoformat(timespec="seconds"))
    db.log(pid, "系統", "檢查進度", basis=("模擬日期 " if simulated else "") + as_of.isoformat(),
           result=f"{len(new)} 項新預警" + (f"，{problem}" if problem else ""), stage=stage)
    return {"new": new, "problem": problem, "channel": channel, "current": current}


# ---------- 例行通知 ----------
def stage_brief(p, stage, today):
    st_row = db.get_stage(p["id"], stage)
    tasks = db.list_tasks(p["id"], stage)
    if st_row and st_row["completed_at"]:
        return f"■ {p['course']}{stage}：已完成繳交"
    if not tasks:
        return ""
    count = {s: sum(1 for t in tasks if t["status"] == s) for s in STATUSES}
    left = (date.fromisoformat(st_row["deadline"]) - today).days if st_row["deadline"] else None
    warns = db.list_warnings(p["id"], stage, status="未處理")
    warns = [w for w in warns if not w["simulated"]]
    soon = [t for t in tasks if t["due_date"] and 0 <= (date.fromisoformat(t["due_date"]) - today).days <= 7 and t["status"] != "完成"]
    lines = [f"■ {p['course']}{stage}" + (f"（再 {left} 天截止）" if left is not None else "")]
    lines.append("任務：" + "、".join(f"{s} {n}" for s, n in count.items() if n))
    if warns:
        lines.append(f"未處理的預警 {len(warns)} 項")
    if soon:
        lines.append("這週到期：" + "、".join(f"{t['code']} {t['name']}（{t['assignee']}，{pl.fmt_date(t['due_date'])}）" for t in soon[:5]))
    return "\n".join(lines)


def weekly_summary(today=None):
    import crosscourse as cc
    today = today or date.today()
    parts = [stage_brief(p, p["current_stage"], today) for p in db.list_projects()]
    parts = [x for x in parts if x]
    clashes = cc.clashes(today)
    text = "\n\n".join(parts) or "目前沒有進行中的小組專題。"
    if clashes:
        text += "\n\n■ 跨課程提醒\n" + "\n".join(c["text"] for c in clashes)
    text += "\n\n這週有其他考試、作業或行程嗎？可以在首頁的「其他行程」加上，Agent 安排時會一起考慮。"
    return text


def daily_reminders(today=None):
    """截止前 2 天起，每天早上提醒組長向組員確認。回傳 [(專題, 訊息)]。"""
    today = today or date.today()
    out = []
    for p in db.list_projects():
        st_row = db.get_stage(p["id"], p["current_stage"])
        if not st_row or not st_row["deadline"] or st_row["completed_at"]:
            continue
        left = (date.fromisoformat(st_row["deadline"]) - today).days
        if 0 <= left <= 2 and st_row["reminder_sent_on"] != today.isoformat():
            todo = [t for t in db.list_tasks(p["id"], p["current_stage"]) if t["status"] != "完成"]
            if not todo:
                continue
            msg = (f"{p['course']}{p['current_stage']}再 {left} 天截止，還有 {len(todo)} 個任務沒完成，記得向組員確認：\n"
                   + "\n".join(f"- {t['code']} {t['name']}（{t['assignee']}，{t['status']}）" for t in todo[:10]))
            out.append((p, msg))
    return out
