"""交易與同時寫入的保護。

- transaction()：要同時寫多張表的動作包在一起，全部成功才寫入，中途出錯整批取消。
  用 BEGIN IMMEDIATE 一開始就取得寫入權，不會做到一半才發現別人正在寫。
- 樂觀鎖（rev）：重要的表有 rev 欄位，每次修改加一。更新時帶上讀到的 rev，
  如果已經被另一個視窗或另一個前端改過，就拒絕並請使用者重新載入，不會默默蓋掉別人的修改。
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

BUSY_TIMEOUT_MS = 5000  # 別的程式正在寫入時，最多等 5 秒，不會馬上報錯


class RuleViolation(Exception):
    """違反資料規則（例如驗收標準還沒全部達成就想標記完成）。訊息可以直接顯示。"""


class StaleWrite(RuleViolation):
    """要修改的資料在讀取之後已經被別的地方改過（版本不同），這次不寫入，避免蓋掉別人的修改（S5）。"""


def prepare(conn, check_version=True):
    """每一條連線都要做的設定。新舊前端、背景程序、工具都經過這裡，規則才會一致。

    - 外鍵、等待時間
    - 寫入守門函式 teamlead_writer()：已升級的資料庫每張表都有觸發器呼叫它，
      沒有登記這個函式的連線（舊版程式、其他工具）一寫入就失敗，不會用舊的方式改壞新結構
    - 資料庫版本與識別碼必須和這一版程式相同，不同就拒絕（例如資料庫被還原成舊版、或是開發中的舊結構）
    """
    from core import migrations
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.create_function("teamlead_writer", 0, lambda: migrations.LATEST, deterministic=True)
    if check_version:
        migrations.require_compatible(conn)
    return conn


def open_conn(db_path, check_version=True):
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        return prepare(conn, check_version)
    except BaseException:
        conn.close()
        raise


@contextmanager
def transaction(db_path=None, conn=None):
    """conn 有給就沿用（在別的交易裡呼叫時），沒給就自己開一個，用完關閉。"""
    if conn is not None:
        yield conn
        return
    import db
    import maintenance
    with maintenance.activity(db.DATA_DIR, "交易"):
        conn = open_conn(db_path or db.DB_PATH)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


@contextmanager
def read(db_path=None):
    """唯讀連線（SQLite 以 mode=ro 開啟，連建立暫存檔都不會）。用一個讀取交易包起來，
    同一次查詢裡看到的是同一個時間點的資料，不會一半舊一半新。"""
    import db
    import maintenance
    with maintenance.activity(db.DATA_DIR, "讀取"):
        path = Path(db_path or db.DB_PATH)
        if not path.exists():
            raise FileNotFoundError("找不到資料庫。")
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
        try:
            prepare(conn)
            conn.execute("BEGIN")
            yield conn
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()


def update_checked(conn, table, row_id, expected_rev, fields: dict):
    """只有在 rev 和讀取時相同才更新，並把 rev 加一。"""
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    cur = conn.execute(f"UPDATE {table} SET {cols}, rev=rev+1 WHERE id=? AND rev=?",
                       (*fields.values(), row_id, expected_rev))
    if cur.rowcount != 1:
        exists = conn.execute(f"SELECT 1 FROM {table} WHERE id=?", (row_id,)).fetchone()
        if not exists:
            raise StaleWrite("這筆資料已經不存在，請重新載入。")
        raise StaleWrite("這筆資料剛剛在別的地方被修改過，為了不蓋掉那邊的修改，這次沒有儲存。請重新載入後再改。")
