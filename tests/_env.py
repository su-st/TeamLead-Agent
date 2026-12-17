"""每次執行測試都使用新的暫存資料夾，並強制模擬模式。要在匯入任何專案模組之前匯入這個檔案。"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="teamlead_test_"))
os.environ["TEAMLEAD_DATA_DIR"] = str(TMP / "data")
os.environ["LLM_MOCK"] = "1"
for key in ("GEMINI_API_KEY", "MOODLE_USERNAME", "MOODLE_PASSWORD", "LINE_CHANNEL_ACCESS_TOKEN", "LINE_USER_ID"):
    os.environ.pop(key, None)  # 測試期間不可能用到真實帳號
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
atexit.register(shutil.rmtree, TMP, True)


def fresh_db():
    """清空暫存資料夾並重新建立資料庫。"""
    import db
    data = Path(os.environ["TEAMLEAD_DATA_DIR"])
    assert TMP in data.parents, "測試資料夾不在暫存區，停止以免碰到正式資料"
    if data.exists():
        shutil.rmtree(data)
    # 前一個測試的還原、遷移留下的資料夾與鎖也要清掉，避免影響下一個測試的判斷
    for leftover in list(TMP.glob("data_*")) + list(TMP.glob("data.maintenance.lock")):
        if leftover.is_dir():
            shutil.rmtree(leftover)
        else:
            leftover.unlink()
    db.init_db()
    return db


def sample_project(db, kind="小組"):
    return db.create_project("測試課程", "測試題目", "測試老師", kind, "", "期末", {"期中": "2026-11-01", "期末": "2026-12-16"})


def reviewed(version_id):
    """測試用：替成果版本建立一次完成的審核（正式完成要求每個版本都有完成的審核）。"""
    from core import deliverables
    rid = deliverables.start_review(version_id, reviewer="組長")
    deliverables.finish_review(rid, [])
    return rid


LEADER_BASIS = "組長逐項檢查過（測試）"
