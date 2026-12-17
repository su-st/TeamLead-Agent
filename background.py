"""背景排程：由 Windows 工作排程器每小時執行一次，不用打開網頁。

每次執行時，依時間決定要做哪些事：
1. 學習平台：距離上次檢查超過 6 小時就檢查，有新資料通知組長。
2. 進度追蹤：依期中企畫書的檢查頻率（依距離截止日調整），到了檢查時刻就檢查，有預警通知組長。
3. 截止前 2 天起，每天早上 9 點提醒組長向組員確認。
4. 每週日晚上 9 點，送出所有專題的進度摘要與跨課程提醒。
5. 每天第一次執行時建立「每日」備份，並清理超過 14 天的每日備份（遷移前、手動等其他備份不會被刪）。
通知以 LINE 為主，沒有設定或失敗時改用 Windows 通知。Agent 只通知組長，不聯絡組員。
"""
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
if __name__ == '__main__':
    os.chdir(HERE)
    sys.path.insert(0, str(HERE))

import db  # noqa: E402
import moodle  # noqa: E402
import notify  # noqa: E402
import progress  # noqa: E402


def check_moodle():
    news = []
    for p in db.list_projects():
        if not moodle.due_for_check(p):
            continue
        try:
            r = moodle.sync(p["id"])
        except moodle.MoodleError as e:
            db.log(p["id"], "學習平台", "背景檢查失敗", result=str(e))
            continue
        changed = [f"{dn['stage']}截止日改成 {dn['platform']}（原本 {dn['old'] or '未設定'}）"
                   for dn in r.get("deadline_notes", []) if dn["kind"] == "applied"]
        if r["added"] or r["updated"] or changed:
            news.append(f"{p['course']}：" + "、".join(
                ([f"新增 {len(r['added'])} 份"] if r["added"] else []) + ([f"老師更新 {len(r['updated'])} 份"] if r["updated"] else [])
                + changed))
    if news:
        notify.send("學習平台有新資料", "\n".join(news) + "\n打開程式就能看到內容，Agent 也會檢查目標要不要更新。")


def check_progress(now, *, scheduled=False):
    failed = set()
    for p in db.list_projects():
        if p["kind"] != "小組":
            continue
        try:
            with progress.check_lock:
                current = db.get_project(p["id"])
                if not current or current["current_stage"] != p["current_stage"]:
                    continue
                st_row = db.get_stage(p["id"], p["current_stage"])
                if st_row and progress.due_now(st_row, now):
                    progress.run_check(p["id"], p["current_stage"], as_of=now.date(), send=not scheduled)
        except Exception:
            if not scheduled:
                raise
            failed.add(p["id"])
    return failed


_guard = threading.Lock()
_stop = threading.Event()
_thread = None
_last_poll = None
_errors = set()
_reason = "未啟動"


def _poll(lock_file):
    global _last_poll, _errors
    import maintenance
    with lock_file:
        while not _stop.is_set():
            try:
                with maintenance.activity(db.DATA_DIR, "進度排程"):
                    _errors = check_progress(datetime.now(), scheduled=True)
            except Exception:
                _errors = None
            _last_poll = time.monotonic()
            _stop.wait(max(1, 60 - datetime.now().second))


def start_progress(folder):
    """正式站只啟動進度輪詢。工作區旁的檔案鎖隨程序退出釋放。"""
    global _thread, _last_poll, _reason
    folder = Path(folder).resolve()
    if (os.getenv("TEAMLEAD_FORMAL") != "1" or os.getenv("TEAMLEAD_NO_NOTIFY") != "1"
            or db.DB_PATH.resolve() != folder / "teamlead.db"):
        raise RuntimeError("進度排程工作區或通知設定不符")
    with _guard:
        if _thread and _thread.is_alive():
            return False
        handle = None
        try:
            handle = folder.with_name(folder.name + ".progress.lock").open("a+b")
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if handle:
                handle.close()
            _reason = "本站未取得排程鎖"
            return False
        _last_poll = None
        _reason = "已停止"
        _stop.clear()
        _thread = threading.Thread(target=_poll, args=(handle,), name="progress-check", daemon=True)
        _thread.start()
        return True


def stop_progress():
    with _guard:
        _stop.set()
        if _thread:
            _thread.join()


def progress_status(project, stage, now=None):
    now = now or datetime.now()
    status = _reason
    alive = _thread and _thread.is_alive() and not _stop.is_set()
    if alive:
        if _last_poll is None:
            status = "首次檢查中"
        elif time.monotonic() - _last_poll > 150:
            status = "輪詢逾時"
        elif _errors is None or project["id"] in _errors:
            status = "檢查異常，下一輪重試"
        else:
            status = "運行中"
    result = dict(status=status, last=stage.get("progress_checked_at"), next=None, due=False, frequency="")
    if project["kind"] != "小組" or stage.get("stage") != project["current_stage"]:
        result["status"] = "非目前小組階段"
    elif stage.get("completed_at"):
        result["status"] = "階段已結束"
    elif not stage.get("deadline") or not stage.get("tasks_confirmed_at"):
        result["status"] = "尚未設定截止日或定案分工"
    else:
        try:
            result["frequency"] = progress.frequency(date.fromisoformat(stage["deadline"]), now.date())[0]
            if alive:
                result["due"] = progress.due_now(stage, now)
                slot = progress.next_check(stage, now)
                result["next"] = slot.isoformat(timespec="minutes") if slot else None
        except (ValueError, TypeError):
            result["status"] = "排程日期異常"
    return result


def daily(now):
    if now.hour < 9:
        return
    for p, msg in progress.daily_reminders(now.date()):
        notify.send("截止前提醒", msg, p["id"])
        db.update_stage(p["id"], p["current_stage"], reminder_sent_on=now.date().isoformat())


def weekly(now):
    sunday = now.date() - timedelta(days=(now.weekday() + 1) % 7)  # 最近的星期日
    due = datetime.combine(sunday, datetime.min.time()) + timedelta(hours=21)
    if now >= due and db.get_meta("weekly_sent") != sunday.isoformat():
        notify.send("每週進度摘要", progress.weekly_summary(now.date()))
        db.set_meta("weekly_sent", sunday.isoformat())


def daily_backup(now, out_dir=None):
    """每天一份備份。清理只刪 14 天前的每日備份，而且至少留 3 份（規則與測試在 tools/backup.py）。"""
    sys.path.insert(0, str(HERE / "tools"))
    import backup
    if backup.has_daily_today(out_dir, today=now):
        return
    path, _ = backup.create(db.DATA_DIR, out_dir, reason="每日例行備份", kind="每日")
    removed = [p.name for p, action, _ in backup.prune(out_dir, now=now, apply=True) if action == "刪除"]
    db.log(None, "系統", "每日備份", result=path.name + (f"，清理 {len(removed)} 份舊的每日備份" if removed else ""))


def main(now=None):
    now = now or datetime.now()
    import maintenance
    maintenance.register_process(db.DATA_DIR, "背景檢查")
    try:
        # 整次背景檢查算一件工作：還原或升級會等它做完，不會在匯入到一半時替換資料
        with maintenance.activity(db.DATA_DIR, "背景檢查"):
            db.init_db()
            _run(now)
    except Exception as e:  # 資料庫需要升級、版本不符或維護中：這次先不做任何事，不改資料
        print(f"{now:%Y-%m-%d %H:%M} 背景檢查略過：{e}")
    finally:
        maintenance.unregister_process(db.DATA_DIR)


def queue_upkeep():
    """沒有開網頁時也處理：中斷的工作對帳、待發送的通知（D2）。工作本身由 worker 執行。"""
    from core import chat, confirmations, notifications, worker
    worker.reconcile()
    confirmations.recover()
    chat.reconcile()
    notifications.retry_failed()
    notifications.deliver_pending()


def _run(now):
    steps = [("每日備份", lambda: daily_backup(now)), ("學習平台", check_moodle), ("進度", lambda: check_progress(now)), ("每日提醒", lambda: daily(now)),
             ("每週摘要", lambda: weekly(now)), ("工作對帳與通知", queue_upkeep)]
    for name, fn in steps:
        try:  # 一項出錯不影響其他項
            fn()
        except Exception as e:
            print(f"{name}失敗：{type(e).__name__}：{e}")
    print(f"{now:%Y-%m-%d %H:%M} 背景檢查完成")


if __name__ == "__main__":
    main()
