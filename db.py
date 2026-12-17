"""SQLite 資料庫。所有資料存在 data/teamlead.db，上傳的檔案存在 data/projects/ 底下。"""
import json
import os
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
from core import netguard
MOCK = netguard.isolated()
# 模擬模式與隔離測試（D6c）用另一個資料夾，假資料不會混進真的專題
# TEAMLEAD_DATA_DIR：測試或隔離環境用，指定另一個資料夾，不會碰到正式資料。沒設定時和原本一樣。
DATA_DIR = (Path(os.environ["TEAMLEAD_DATA_DIR"]) if os.getenv("TEAMLEAD_DATA_DIR")
            else Path(__file__).parent / ("data_mock" if MOCK else "data"))
if MOCK:
    # Includes explicit overrides, aliases and directory junctions.
    _live = (Path(__file__).parent / "data").resolve()
    DATA_DIR = DATA_DIR.resolve()
    if DATA_DIR.is_relative_to(_live) or (DATA_DIR / "teamlead.db").resolve().is_relative_to(_live):
        raise RuntimeError("隔離執行禁止指定正式資料位置")
DB_PATH = DATA_DIR / "teamlead.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    course TEXT NOT NULL,          -- 課程名稱
    topic TEXT,                    -- 專題題目（可先空著）
    teacher TEXT,                  -- 授課老師
    kind TEXT NOT NULL,            -- 個人 或 小組
    ai_policy TEXT,                -- 該課程的 AI 使用規範
    current_stage TEXT NOT NULL DEFAULT '期中',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,           -- 期中 或 期末
    deadline TEXT,                 -- 截止日 YYYY-MM-DD
    goal_summary TEXT,             -- 主控 Agent 對這個階段作業的理解摘要
    goal_questions TEXT,           -- 主控 Agent 提出的待確認問題
    goals_confirmed_at TEXT,
    UNIQUE (project_id, stage)
);
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,            -- 組長 或 組員
    consent INTEGER NOT NULL DEFAULT 0  -- 是否同意使用其內容
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,           -- 期中 或 期末
    doc_type TEXT NOT NULL,        -- 作業要求、評分標準、範本、老師回饋、成果文件、其他
    filename TEXT NOT NULL,
    path TEXT NOT NULL,
    text TEXT,                     -- 轉出的文字
    uploaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,           -- 期中 或 期末
    item TEXT NOT NULL,            -- 目標項目
    criteria TEXT,                 -- 驗收標準
    source TEXT NOT NULL,          -- 老師評分標準、老師回饋、期中計畫、Agent建議、組長新增
    basis TEXT,                    -- 依據（文件出處）
    status TEXT NOT NULL,          -- 待確認 或 已確認
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,           -- 期中 或 期末
    name TEXT NOT NULL,
    assignee TEXT,
    workload INTEGER,
    start_date TEXT,
    due_date TEXT,
    status TEXT NOT NULL DEFAULT '未開始',
    package_md TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,           -- 期中 或 期末
    task_id INTEGER REFERENCES tasks(id),
    name TEXT NOT NULL,
    kind TEXT                      -- 文件、簡報、程式
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_id INTEGER NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    version_no INTEGER NOT NULL,
    content TEXT,
    file_path TEXT,
    author_type TEXT,              -- 組員、組長、製作Agent
    author_name TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    goal_id INTEGER REFERENCES goals(id),
    level TEXT,                    -- 符合、部分符合、不符合
    issue TEXT,
    basis TEXT,
    rule_ids TEXT,
    leader_mark TEXT,              -- 確認 或 誤判
    mark_reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    item TEXT,
    result TEXT,
    evidence TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    line TEXT,                     -- 負責線，整份報告為空
    task_codes TEXT,               -- 這份成果對應的任務編號，例如 T1、T7
    filename TEXT NOT NULL,
    path TEXT,
    source TEXT,                   -- 上傳、資料夾
    source_key TEXT,               -- 資料夾中的相對路徑，用來判斷是不是同一份檔案的新版本
    sha TEXT,
    version_no INTEGER DEFAULT 1,
    author TEXT,
    text TEXT,
    chunks TEXT,                   -- 切段結果（JSON）
    mapping TEXT,                  -- 整份報告時，各任務對應的段落（JSON）
    verify TEXT,                   -- 程式核驗結果（JSON）
    review TEXT,                   -- 審核 Agent 結果（JSON）
    status TEXT,                   -- 待審核、已審核、審核失敗
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS progress_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    as_of TEXT NOT NULL,           -- 檢查時用的日期（Demo 可以用模擬日期）
    simulated INTEGER DEFAULT 0,
    data TEXT,                     -- 每個任務的檔案、字數、最後編輯（JSON）
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    task_code TEXT,
    cond TEXT,                     -- 觸發的條件：過半仍空白、連續沒有編輯、截止前未完成
    detail TEXT,
    message TEXT,                  -- 擬好給組員的提醒訊息
    as_of TEXT,
    simulated INTEGER DEFAULT 0,
    notified_by TEXT,              -- LINE、Windows 通知，或還沒通知
    status TEXT DEFAULT '未處理',   -- 未處理、已處理
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,            -- 小組專題以外的行程：個人作業、考試、檢定、競賽
    date TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    layer TEXT NOT NULL,           -- 專題、課程、教師、共用、個人、通用
    strength TEXT NOT NULL,        -- 必須 或 偏好
    scope_value TEXT,              -- 適用對象，例如課程名稱或老師姓名
    source TEXT,
    confirmed_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    stage TEXT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,           -- 組長、主控Agent、製作Agent、審核Agent、核驗Agent、系統
    action TEXT NOT NULL,
    basis TEXT,
    result TEXT
);
"""


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def connect():
    """開啟資料庫，用完一定關閉。Windows 上沒關閉的連線會鎖住檔案。"""
    import maintenance
    from core import tx
    # 登記這件工作：還原或遷移開始後不能再開新連線，已經在進行的工作會被等到結束
    with maintenance.activity(DATA_DIR, "資料庫"):
        DATA_DIR.mkdir(exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=5)
        try:
            tx.prepare(conn)  # 外鍵、等待時間、寫入守門函式、資料庫版本檢查
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db():
    """準備資料庫。

    - 全新的資料庫：直接建到最新版。
    - 舊版資料庫：不自動升級，丟出 NeedsMigration，請組長先用 tools/migrate.py 試跑、看報告、再決定。
      這樣程式更新不會在開啟時默默改掉正式資料。
    """
    import maintenance
    from core import migrations, tx
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with maintenance.activity(DATA_DIR, "啟動"):
        conn = tx.open_conn(DB_PATH, check_version=False)
        try:
            if not migrations.user_tables(conn):
                migrations.apply_all(conn, DATA_DIR)
            else:
                migrations.require_compatible(conn)
        finally:
            conn.close()


NEW_COLUMNS = {
    "stages": [
        ("completed_at", "TEXT"),              # 組長標記這個階段已完成繳交的時間。標記後不再提醒、不再檢查進度
        ("group_no", "TEXT"),                  # 這個階段的組別。期中、期末的組號可能不同，例如期末依報告順序重新編號
        ("progress_rules", "TEXT"),            # 進度預警的門檻（JSON），組長可以調整
        ("progress_checked_at", "TEXT"),       # 上次自動檢查進度的時間
        ("reminder_sent_on", "TEXT"),          # 截止前每天提醒，上次送出的日期
        ("buffer_days", "INTEGER DEFAULT 7"),  # 預留給組長審核、修改與整合的天數
        ("early_days", "INTEGER DEFAULT 0"),   # 因為跨課程撞期，組員截止日額外提前的天數（含在預留天數裡）
        ("buffer_note", "TEXT"),               # 時間不夠時，組長選擇的處理方式
        ("split_note", "TEXT"),                # 主控 Agent 的拆分說明
        ("coverage_notes", "TEXT"),            # 不需要獨立任務的目標與理由（JSON）
        ("tasks_confirmed_at", "TEXT"),
        ("leader_pick", "TEXT"),               # 組長挑的任務編號，空字串代表不挑
        ("lots_confirmed_at", "TEXT"),
        ("lottery_done_at", "TEXT"),
        ("phases", "TEXT"),                    # 階段清單（JSON）：名稱、說明、截止日
        ("lines", "TEXT"),                     # 負責線清單（JSON）：名稱、說明
        ("goal_check", "TEXT"),                # 審核 Agent 的目標檢查結果（JSON）
        ("goal_check_at", "TEXT"),
        ("topic", "TEXT"),             # 這個階段的題目。期中、期末是不同題目時各自記錄，延續時兩個階段相同
        ("topic_note", "TEXT"),        # 題目說明：範圍、切入角度、打算用的資料（組長自己寫或和其他 AI 討論後貼上）
        ("topic_risks", "TEXT"),       # 確認題目時已知的風險（JSON），設定目標與拆任務時會提醒
        ("topic_source", "TEXT"),      # 組長自訂，或採用 Agent 建議的第幾個
        ("topic_candidates", "TEXT"),  # Agent 上次提出的候選題目（JSON）
        ("topic_check", "TEXT"),       # Agent 對組長自訂題目的檢查結果（JSON）
    ],
    "projects": [
        ("submit_folder", "TEXT"),  # 組員交件的共用資料夾
        ("continues", "INTEGER DEFAULT 1"),  # 期末是否延續期中的題目。0 代表期中、期末是不同題目的獨立報告
        ("group_no", "TEXT"),              # 組別，例如「第九組」，用來從全班的評語擷取自己組的部分
        ("moodle_course_id", "INTEGER"),   # 綁定的學習平台課程
        ("moodle_course_name", "TEXT"),
        ("moodle_checked_at", "TEXT"),     # 上次檢查學習平台的時間
        ("moodle_candidates", "TEXT"),     # 上次檢查時，沒有自動匯入、可以讓組長勾選的項目（JSON）
        ("moodle_last_report", "TEXT"),    # 上次檢查的結果（JSON），背景檢查的結果也存在這裡
    ],
    "rules": [
        ("kind", "TEXT DEFAULT '寫作'"),   # 寫作：怎麼寫。審核：審核 Agent 判斷時要遵守的事（來自誤判理由）
        ("form", "TEXT DEFAULT '全部'"),   # 適用形式：全部、書面報告、簡報、程式
        ("status", "TEXT DEFAULT '採用'"), # 建議（Agent 提出，等組長確認）、採用、不採用
        ("example", "TEXT"),               # 原文例句，程式核對過確實存在
        ("example_src", "TEXT"),           # 例句出自哪份文件
        ("reason", "TEXT"),                # Agent 提出這條規則、建議這一層的理由
        ("origin", "TEXT"),                # 手動、範例報告、修改比對、老師回饋、審核標記
        ("conflicts", "TEXT"),             # 互相衝突的規則編號（JSON）
        ("project_id", "INTEGER"),         # 在哪個專題提出
        ("updated_at", "TEXT"),
    ],
    "submissions": [
        ("revision", "TEXT"),       # 製作 Agent 修改副本的紀錄（JSON）：根據哪一版、每一處修改、有沒有解決
    ],
    "documents": [
        ("source", "TEXT"),         # 上傳、老師口頭說明、學習平台
        ("source_key", "TEXT"),     # 學習平台上的項目編號，用來判斷老師有沒有更新
        ("page_range", "TEXT"),     # 只使用部分頁數，例如「22-36」（老師把要求放在一份大檔案的其中幾頁）
        ("sha", "TEXT"),
    ],
    "tasks": [
        ("status_manual", "INTEGER"),  # 1 代表狀態是組長手動設定的，自動判斷不會覆蓋
        ("code", "TEXT"),           # 任務編號 T1、T2
        ("task_type", "TEXT"),      # 文件撰寫、簡報製作、數據分析、模型訓練、系統開發、文獻整理、其他
        ("goal_refs", "TEXT"),      # 對應目標編號，例如 G1、G3
        ("description", "TEXT"),    # 要做什麼
        ("criteria", "TEXT"),       # 完成標準，一行一項
        ("deliverable", "TEXT"),    # 交付格式
        ("depends_on", "TEXT"),     # 前置任務編號
        ("ai_prompt", "TEXT"),      # 可以直接交給 AI 的提示
        ("code_template", "TEXT"),  # 程式碼範本與執行說明
        ("lot", "TEXT"),            # 舊版的籤，新版改用負責線
        ("line", "TEXT"),           # 負責線名稱，抽籤抽的是線
        ("phase", "TEXT"),          # 階段名稱
    ],
}


def query(sql, params=()):
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def execute(sql, params=()):
    with connect() as conn:
        cur = conn.execute(sql, params)
        return cur.lastrowid


STAGES = ["期中", "期末"]


def log(project_id, actor, action, basis="", result="", stage=None):
    execute(
        "INSERT INTO logs (project_id, stage, ts, actor, action, basis, result) VALUES (?,?,?,?,?,?,?)",
        (project_id, stage, now(), actor, action, basis, result),
    )


# ---------- 專題與階段 ----------
def project_label(p):
    topic = p.get("topic")
    if p.get("id"):
        topic = stage_topic(p["id"], p.get("current_stage") or "期中")["topic"] or topic
    return f"{p['course']}／{topic or '題目未定'}"


def stage_topic(pid, stage):
    """這個階段的題目、說明與已知風險。期中、期末延續同一個題目時，兩個階段的內容相同。"""
    p = get_project(pid)
    st_row = get_stage(pid, stage) or {}
    topic = st_row.get("topic") or (p["topic"] if p and (p["continues"] if p["continues"] is not None else 1) else "")
    try:
        risks = json.loads(st_row.get("topic_risks") or "[]")
    except json.JSONDecodeError:
        risks = []
    return {"topic": topic or "", "note": st_row.get("topic_note") or "", "risks": risks,
            "source": st_row.get("topic_source") or ""}


def set_topic(pid, stage, topic, note="", risks=(), source="組長自訂"):
    """確認題目。延續同一個題目時兩個階段一起更新，不同題目時只更新這個階段。"""
    p = get_project(pid)
    cont = p["continues"] if p["continues"] is not None else 1
    targets = STAGES if cont else [stage]
    for stg in targets:
        update_stage(pid, stg, topic=topic, topic_note=note, topic_source=source,
                     topic_risks=json.dumps(list(risks), ensure_ascii=False))
    if cont or stage == p["current_stage"]:
        execute("UPDATE projects SET topic=? WHERE id=?", (topic, pid))
    log(pid, "組長", "確認題目", basis=source,
        result=topic + (f"。已知風險：{'、'.join(risks)}" if risks else ""), stage=None if cont else stage)


def list_projects():
    return query("SELECT * FROM projects ORDER BY id")


def get_project(pid):
    rows = query("SELECT * FROM projects WHERE id=?", (pid,))
    return rows[0] if rows else None


def create_project(course, topic, teacher, kind, ai_policy, current_stage, deadlines):
    from core import datasource
    from core.tx import transaction
    with transaction() as c:  # 專題、階段與資料來源一起寫入
        pid = c.execute(
            "INSERT INTO projects (course, topic, teacher, kind, ai_policy, current_stage, created_at) VALUES (?,?,?,?,?,?,?)",
            (course, topic, teacher, kind, ai_policy, current_stage, now()),
        ).lastrowid
        for i, st in enumerate(STAGES, 1):
            c.execute("INSERT INTO stages (project_id, stage, deadline, position) VALUES (?,?,?,?)", (pid, st, deadlines.get(st), i))
        datasource.mark_on_create(c, pid)
    (DATA_DIR / "projects" / str(pid)).mkdir(parents=True, exist_ok=True)
    log(pid, "組長", "建立專題", result=project_label({"course": course, "topic": topic}))
    return pid


def update_project(pid, deadlines=None, **fields):
    if fields:
        cols = ", ".join(f"{k}=?" for k in fields)
        execute(f"UPDATE projects SET {cols}, rev=rev+1 WHERE id=?", (*fields.values(), pid))
    for st, d in (deadlines or {}).items():
        update_stage(pid, st, deadline=d)


def get_stage(pid, stage):
    rows = query("SELECT * FROM stages WHERE project_id=? AND stage=?", (pid, stage))
    return rows[0] if rows else None


def update_stage(pid, stage, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    execute(f"UPDATE stages SET {cols}, rev=rev+1 WHERE project_id=? AND stage=?", (*fields.values(), pid, stage))


def list_stages(pid):
    """這個專題的所有階段（依順序）。資料層支援自訂名稱與不限數量，畫面目前仍以期中、期末為主。"""
    return query("SELECT * FROM stages WHERE project_id=? ORDER BY position, id", (pid,))


# ---------- 文件 ----------
TYPE_SEP = "、"  # 一份文件可以同時是多種類型，例如「作業要求、評分標準、範本」


def doc_types(d):
    """回傳一份文件的類型清單。"""
    return [t for t in (d["doc_type"] or "").split(TYPE_SEP) if t]


def has_type(d, *types):
    return any(t in doc_types(d) for t in types)


def file_path(stored, must_exist=True):
    """資料庫裡記錄的檔案位置 → 實際路徑。只接受資料資料夾裡的檔案，其他一律拒絕（見 core/paths.py）。"""
    from core import paths
    return paths.resolve(stored, DATA_DIR, must_exist=must_exist)


def file_problem(stored):
    """檔案能不能使用：可以用回傳空字串，否則回傳可以顯示給組長的原因。"""
    from core import paths
    try:
        file_path(stored)
        return ""
    except paths.PathError as e:
        return str(e)


def store_path(path):
    """實際路徑 → 要存進資料庫的相對路徑。"""
    from core import paths
    return paths.to_stored(path, DATA_DIR)


def _as_activity(fn):
    """整個函式（寫檔加寫資料庫）算一件工作，維護會等它整個做完。"""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        import maintenance
        with maintenance.activity(DATA_DIR, fn.__name__):
            return fn(*a, **k)
    return run


@_as_activity
def add_document(pid, stage, doc_type, filename, data: bytes, text, source="上傳", source_key=None, sha=None):
    from core import paths
    folder = DATA_DIR / "projects" / str(pid) / stage
    folder.mkdir(parents=True, exist_ok=True)
    safe = Path(filename).name  # 只取檔名，檔名裡帶的資料夾或「..」不會被用來決定存放位置
    if not safe or safe in (".", ".."):
        raise paths.PathError("檔名不正確。")
    path, n = folder / safe, 2
    while path.exists():  # 同名檔案不覆蓋，改存成「檔名_2」
        path = folder / f"{Path(safe).stem}_{n}{Path(safe).suffix}"
        n += 1
    stored = store_path(path)  # 先確認在資料資料夾內才寫檔
    path.write_bytes(data)
    doc_id = execute(
        "INSERT INTO documents (project_id, stage, doc_type, filename, path, text, uploaded_at, source, source_key, sha)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (pid, stage, doc_type, filename, stored, text, now(), source, source_key, sha),
    )
    action = {"上傳": "上傳文件", "老師口頭說明": "記下老師口頭說明", "學習平台": "從學習平台匯入",
              "討論資料整理": "採用討論資料裡的老師要求"}.get(source, "新增文件")
    actor = {"學習平台": "學習平台"}.get(source, "組長")
    if source != "討論資料整理":  # 這個在 discussion_agent 另外記錄
        log(pid, actor, action, result=f"{doc_type}：{filename}", stage=stage)
    return doc_id


@_as_activity
def update_document(doc_id, data: bytes, text, sha=None):
    """老師在學習平台更新了內容：換成新版，更新時間改成現在，目標檢查才會發現有新資料。
    原檔不存在時照樣寫回原本記錄的位置（仍限定在資料資料夾內）。"""
    d = query("SELECT * FROM documents WHERE id=?", (doc_id,))[0]
    target = file_path(d["path"], must_exist=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    execute("UPDATE documents SET text=?, sha=?, uploaded_at=? WHERE id=?", (text, sha, now(), doc_id))


def get_document(doc_id):
    rows = query("SELECT * FROM documents WHERE id=?", (doc_id,))
    return rows[0] if rows else None


def list_documents(pid, stage=None):
    if stage:
        return query("SELECT * FROM documents WHERE project_id=? AND stage=? ORDER BY doc_type, id", (pid, stage))
    return query("SELECT * FROM documents WHERE project_id=? ORDER BY stage, doc_type, id", (pid,))


def update_document_type(doc_id, doc_type):
    rows = query("SELECT * FROM documents WHERE id=?", (doc_id,))
    if rows and rows[0]["doc_type"] != doc_type:
        execute("UPDATE documents SET doc_type=? WHERE id=?", (doc_type, doc_id))
        log(rows[0]["project_id"], "組長", "修改文件類型",
            result=f"{rows[0]['filename']}：{rows[0]['doc_type']} → {doc_type}", stage=rows[0]["stage"])


def delete_document(doc_id):
    rows = query("SELECT * FROM documents WHERE id=?", (doc_id,))
    if rows:
        d = rows[0]
        if d["source"] == "學習平台" and d["source_key"]:
            # 組長刪掉的學習平台文件，下次檢查不再自動匯入，除非老師改了內容
            set_meta(f"moodle_ignore:{d['project_id']}:{d['source_key']}", d["sha"] or "")
        execute("DELETE FROM documents WHERE id=?", (doc_id,))
        log(rows[0]["project_id"], "組長", "刪除文件", result=rows[0]["filename"], stage=rows[0]["stage"])


# ---------- 成員 ----------
def list_members(pid):
    """目前在組的成員。移出小組的成員不刪除（同意紀錄與歷史要保留），只是不列出。"""
    return query("SELECT * FROM members WHERE project_id=? AND removed_at IS NULL ORDER BY role DESC, id", (pid,))


def _consent_row(conn, member_id, decision, method, by):
    conn.execute("INSERT INTO member_consents (member_id, scope, decision, method, evidence, effective_at, recorded_by, recorded_at)"
                 " VALUES (?,'使用內容',?,?,?,?,?,?)",
                 (member_id, decision, method, "組長在成員表變更勾選", now(), by, now()))


def replace_members(pid, members, by="組長", base=None):
    """依 id 更新成員：有 id 的更新那一筆，沒有 id 的新增，清單裡不見的標記為移出（不刪除）。
    勾選或取消「已同意使用其內容」時，同時新增一筆同意或撤回紀錄。base 是讀取時的版本快照，給了就先檢查（S5）。"""
    ts = now()
    with connect() as conn:
        if base is not None:
            from core.tx import StaleWrite
            conn.execute("BEGIN IMMEDIATE")
            cur = {r[0]: r[1] for r in conn.execute("SELECT id, rev FROM members WHERE project_id=? AND removed_at IS NULL", (pid,))}
            if cur != {int(b["id"]): int(b["rev"]) for b in base}:
                raise StaleWrite("成員名單在你讀取之後已經被修改，這次沒有儲存。請重新載入後再改。")
        current = {r["id"]: dict(r) for r in conn.execute(
            "SELECT * FROM members WHERE project_id=? AND removed_at IS NULL", (pid,))}
        keep = set()
        for m in members:
            consent = int(bool(m.get("consent")))
            mid = m.get("id")
            if mid in current:
                keep.add(mid)
                old = current[mid]
                if (old["name"], old["role"]) != (m["name"], m["role"]):
                    conn.execute("UPDATE members SET name=?, role=?, updated_at=?, rev=rev+1 WHERE id=?",
                                 (m["name"], m["role"], ts, mid))
                if int(old["consent"] or 0) != consent:
                    conn.execute("UPDATE members SET consent=?, updated_at=?, rev=rev+1 WHERE id=?", (consent, ts, mid))
                    _consent_row(conn, mid, "同意" if consent else "撤回", "組長勾選", by)
            else:
                cur = conn.execute("INSERT INTO members (project_id, name, role, consent, updated_at) VALUES (?,?,?,?,?)",
                                   (pid, m["name"], m["role"], consent, ts))
                if consent:
                    _consent_row(conn, cur.lastrowid, "同意", "組長勾選", by)
        for mid in set(current) - keep:
            conn.execute("UPDATE members SET removed_at=?, updated_at=?, rev=rev+1 WHERE id=?", (ts, ts, mid))
    log(pid, by, "更新成員", result=f"共 {len(members)} 人")


def consent_history(member_id):
    return query("SELECT * FROM member_consents WHERE member_id=? ORDER BY id", (member_id,))


def current_consent(member_id, scope="使用內容"):
    """最新一筆同意紀錄的結果。沒有紀錄回傳「未紀錄」（不代表不同意，也不代表同意）。"""
    rows = query("SELECT decision FROM member_consents WHERE member_id=? AND scope=? ORDER BY id DESC LIMIT 1",
                 (member_id, scope))
    return rows[0]["decision"] if rows else "未紀錄"


# ---------- 目標 ----------
GOAL_CONTENT = ("item", "criteria", "source", "basis")


def _check_base(conn, table, pid, stage, base, label):
    """版本檢查：base 是讀取時的 [{id, rev}]。目前的資料（含新增、移除）和讀取時不同就停止。"""
    from core.tx import StaleWrite
    conn.execute("BEGIN IMMEDIATE")  # 先取得寫入鎖，檢查和寫入之間不會被別的程式插進來
    cur = {r[0]: r[1] for r in conn.execute(f"SELECT id, rev FROM {table} WHERE project_id=? AND stage=? AND removed_at IS NULL",
                                            (pid, stage))}
    want = {int(b["id"]): int(b["rev"]) for b in base}
    if cur != want:
        raise StaleWrite(f"{label}在你讀取之後已經被修改（可能是新版介面、對話或另一個視窗），這次沒有儲存。請重新載入後再改。")


def snapshot(table, pid, stage):
    """目前的版本快照，給之後的修改做版本檢查。table：goals 或 tasks。"""
    if table not in ("goals", "tasks"):
        raise ValueError(table)
    return [{"id": r["id"], "rev": r["rev"]} for r in query(
        f"SELECT id, rev FROM {table} WHERE project_id=? AND stage=? AND removed_at IS NULL ORDER BY id", (pid, stage))]


def list_goals(pid, stage):
    """目前有效的目標，依清單順序。畫面上的 G 編號就是這個順序（第幾個）。"""
    return query("SELECT * FROM goals WHERE project_id=? AND stage=? AND removed_at IS NULL ORDER BY position, id",
                 (pid, stage))


def replace_goals(pid, stage, goals, status, by="組長", base=None, *, connection=None):
    """依 id 更新目標：有 id 的更新那一筆（內容有變就多一個版本），沒有 id 的新增，
    清單裡不見的標記為移除。編號不再因為刪掉前面的目標而整批重建。
    目標順序變了以後，任務表上顯示的目標編號會依「任務對應的目標 id」重新產生，不會指錯。"""
    ts = now()
    with (connect() if connection is None else nullcontext(connection)) as conn:
        if base is not None:
            _check_base(conn, "goals", pid, stage, base, "目標")
        current = {r["id"]: dict(r) for r in conn.execute(
            "SELECT * FROM goals WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage))}
        keep = set()
        for pos, g in enumerate(goals, 1):
            row = {"item": g["item"], "criteria": g.get("criteria", "") or "", "source": g.get("source") or "組長新增",
                   "basis": g.get("basis", "") or ""}
            gid = g.get("id")
            if gid in current and gid not in keep:
                keep.add(gid)
                old = current[gid]
                changed = any((old[f] or "") != (row[f] or "") for f in GOAL_CONTENT)
                if changed:
                    ver = old["version_no"] + 1
                    conn.execute("UPDATE goals SET item=?, criteria=?, source=?, basis=?, status=?, position=?, version_no=?,"
                                 " updated_at=?, rev=rev+1 WHERE id=?",
                                 (*[row[f] for f in GOAL_CONTENT], status, pos, ver, ts, gid))
                    conn.execute("INSERT INTO goal_versions (goal_id, version_no, item, criteria, source, basis, status, changed_by,"
                                 " created_at) VALUES (?,?,?,?,?,?,?,?,?)", (gid, ver, *[row[f] for f in GOAL_CONTENT], status, by, ts))
                elif old["status"] != status or old["position"] != pos:
                    conn.execute("UPDATE goals SET status=?, position=?, updated_at=?, rev=rev+1 WHERE id=?", (status, pos, ts, gid))
            else:
                cur = conn.execute("INSERT INTO goals (project_id, stage, item, criteria, source, basis, status, created_at, position,"
                                   " version_no, updated_at) VALUES (?,?,?,?,?,?,?,?,?,1,?)",
                                   (pid, stage, *[row[f] for f in GOAL_CONTENT], status, ts, pos, ts))
                conn.execute("INSERT INTO goal_versions (goal_id, version_no, item, criteria, source, basis, status, changed_by,"
                             " created_at) VALUES (?,1,?,?,?,?,?,?,?)", (cur.lastrowid, *[row[f] for f in GOAL_CONTENT], status, by, ts))
        for gid in set(current) - keep:
            conn.execute("UPDATE goals SET removed_at=?, updated_at=?, rev=rev+1 WHERE id=?", (ts, ts, gid))
        _refresh_goal_refs(conn, pid, stage)


def goal_history(goal_id):
    return query("SELECT * FROM goal_versions WHERE goal_id=? ORDER BY version_no", (goal_id,))


# ---------- 任務 ----------
WORKLOAD = {"輕": 1, "中": 2, "重": 3}
WORKLOAD_NAME = {v: k for k, v in WORKLOAD.items()}
SEP = "、"


def split_refs(text):
    """把「G1、G3」或「G1,G3」轉成清單。"""
    import re

    return [x for x in re.split(r"[、,，\s]+", text or "") if x]


def list_tasks(pid, stage):
    rows = query("SELECT * FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL ORDER BY id", (pid, stage))
    return sorted(rows, key=lambda t: int(t["code"][1:]) if (t["code"] or "")[1:].isdigit() else 9999)


TASK_FIELDS = ["code", "name", "task_type", "line", "phase", "goal_refs", "description", "criteria", "deliverable",
               "workload", "depends_on", "ai_prompt", "code_template", "due_date", "assignee", "lot", "workload_basis"]


def _task_snapshot(row):
    return json.dumps({f: row.get(f) for f in TASK_FIELDS}, ensure_ascii=False)


def _active_goal_ids(conn, pid, stage):
    return [r[0] for r in conn.execute(
        "SELECT id FROM goals WHERE project_id=? AND stage=? AND removed_at IS NULL ORDER BY position, id", (pid, stage))]


def _sync_links(conn, pid, stage, task_ids=None):
    """依任務表上寫的目標編號（G1、G3）與前置任務（T2），更新以 id 記錄的對應。
    寫錯或找不到的編號不建立對應（畫面上本來就會提示）。原本由舊資料轉來、待確認的對應維持待確認。"""
    goal_ids = _active_goal_ids(conn, pid, stage)
    tasks = [dict(r) for r in conn.execute(
        "SELECT id, code, goal_refs, depends_on FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage))]
    by_code = {t["code"]: t["id"] for t in tasks if t["code"]}
    ts = now()
    for t in tasks:
        if task_ids is not None and t["id"] not in task_ids:
            continue
        want = set()
        for ref in split_refs(t["goal_refs"]):
            if ref[:1] in "Gg" and ref[1:].isdigit() and 1 <= int(ref[1:]) <= len(goal_ids):
                want.add(goal_ids[int(ref[1:]) - 1])
        have = {r[0] for r in conn.execute(
            "SELECT l.goal_id FROM task_goal_links l JOIN goals g ON g.id=l.goal_id WHERE l.task_id=? AND g.removed_at IS NULL",
            (t["id"],))}
        for gid in have - want:
            conn.execute("DELETE FROM task_goal_links WHERE task_id=? AND goal_id=?", (t["id"], gid))
        for gid in want - have:
            conn.execute("INSERT OR IGNORE INTO task_goal_links (task_id, goal_id, origin, confirmed, created_at) VALUES (?,?,'編輯',1,?)",
                         (t["id"], gid, ts))
        deps = {by_code[r] for r in split_refs(t["depends_on"]) if r in by_code and by_code[r] != t["id"]}
        old_deps = {r[0] for r in conn.execute("SELECT depends_on_id FROM task_dependencies WHERE task_id=?", (t["id"],))}
        for d in old_deps - deps:
            conn.execute("DELETE FROM task_dependencies WHERE task_id=? AND depends_on_id=?", (t["id"], d))
        for d in deps - old_deps:
            conn.execute("INSERT INTO task_dependencies (task_id, depends_on_id, created_at) VALUES (?,?,?)", (t["id"], d, ts))


def _sync_criteria(conn, task_id, text):
    """任務的「完成標準」文字（一行一項）同步成逐項驗收標準。
    內容沒變的保留原本的編號與強度，新的一行預設「待確認」強度，刪掉的一行標記移除（已經被驗收引用過的紀錄保留）。"""
    from core.migrations import split_criteria
    want = split_criteria(text)
    cur = [dict(r) for r in conn.execute(
        "SELECT id, content FROM acceptance_criteria WHERE task_id=? AND removed_at IS NULL ORDER BY position, id", (task_id,))]
    pool = {}
    for r in cur:
        pool.setdefault(r["content"], []).append(r["id"])
    keep = set()
    for pos, content in enumerate(want, 1):
        if pool.get(content):
            cid = pool[content].pop(0)
            keep.add(cid)
            conn.execute("UPDATE acceptance_criteria SET position=? WHERE id=?", (pos, cid))
        else:
            conn.execute("INSERT INTO acceptance_criteria (task_id, position, content, strength, source, created_at)"
                         " VALUES (?,?,?,'待確認','任務完成標準',?)", (task_id, pos, content, now()))
    for r in cur:
        if r["id"] not in keep:
            conn.execute("UPDATE acceptance_criteria SET removed_at=? WHERE id=?", (now(), r["id"]))


def _sync_assignees(conn, task_id, text):
    """任務表上的負責人文字（可多人，用「、」隔開）同步成多人負責紀錄。
    只對應同一個專題、名字完全相同的成員，對不到的名字不建立（畫面上仍顯示原文字）。"""
    t = conn.execute("SELECT project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
    want = set()
    for name in split_refs(text):
        rows = conn.execute("SELECT id FROM members WHERE project_id=? AND name=? AND removed_at IS NULL",
                            (t["project_id"], name)).fetchall()
        if len(rows) == 1:
            want.add(rows[0][0])
    have = {r[0]: r[1] for r in conn.execute(
        "SELECT member_id, id FROM task_assignees WHERE task_id=? AND removed_at IS NULL", (task_id,))}
    for mid in set(have) - want:
        conn.execute("UPDATE task_assignees SET removed_at=? WHERE id=?", (now(), have[mid]))
    for mid in want - set(have):
        conn.execute("INSERT INTO task_assignees (task_id, member_id, assigned_at) VALUES (?,?,?)", (task_id, mid, now()))


def _refresh_goal_refs(conn, pid, stage):
    """目標順序或內容變動後，依 id 對應重新寫出任務表上的目標編號文字。"""
    goal_ids = _active_goal_ids(conn, pid, stage)
    code = {gid: f"G{i}" for i, gid in enumerate(goal_ids, 1)}
    for t in conn.execute("SELECT id, goal_refs FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL",
                          (pid, stage)).fetchall():
        linked = [r[0] for r in conn.execute("SELECT goal_id FROM task_goal_links WHERE task_id=?", (t["id"],))]
        refs = SEP.join(code[g] for g in goal_ids if g in linked)
        if refs != (t["goal_refs"] or ""):
            conn.execute("UPDATE tasks SET goal_refs=?, rev=rev+1 WHERE id=?", (refs, t["id"]))


def replace_tasks(pid, stage, tasks, by="組長", base=None, *, connection=None):
    """依 id 更新任務：有 id 的更新那一筆（內容有變就多一個版本），沒有 id 的新增，清單裡不見的標記為移除。
    base 是讀取時的版本快照，給了就先做版本檢查（S5）。"""
    ts = now()
    with (connect() if connection is None else nullcontext(connection)) as conn:
        if base is not None:
            _check_base(conn, "tasks", pid, stage, base, "任務")
        current = {r["id"]: dict(r) for r in conn.execute(
            "SELECT * FROM tasks WHERE project_id=? AND stage=? AND removed_at IS NULL", (pid, stage))}
        incoming_ids = {t.get("id") for t in tasks if t.get("id") in current}
        # 先把要移除的任務標記掉，新任務才能沿用它們的編號（同一階段使用中的編號不能重複）
        for tid in set(current) - incoming_ids:
            conn.execute("UPDATE tasks SET removed_at=?, updated_at=?, rev=rev+1 WHERE id=?", (ts, ts, tid))
        for t in tasks:  # 編號互換（T1 和 T2 對調）時，先清掉會變動的編號，避免中途撞號
            if t.get("id") in current and "code" in t and t["code"] != current[t["id"]]["code"]:
                conn.execute("UPDATE tasks SET code=NULL WHERE id=?", (t["id"],))
        keep = set()
        for pos, t in enumerate(tasks, 1):
            tid = t.get("id")
            cols = [f for f in TASK_FIELDS if f in t]
            if tid in current and tid not in keep:
                keep.add(tid)
                old = current[tid]
                diff = [c for c in cols if old.get(c) != t[c]]
                if diff:
                    merged = {**old, **{c: t[c] for c in cols}}
                    ver = old["version_no"] + 1
                    conn.execute(f"UPDATE tasks SET {', '.join(c + '=?' for c in diff)}, position=?, version_no=?, updated_at=?,"
                                 " rev=rev+1 WHERE id=?", (*[t[c] for c in diff], pos, ver, ts, tid))
                    conn.execute("INSERT INTO task_versions (task_id, version_no, data, changed_by, created_at) VALUES (?,?,?,?,?)",
                                 (tid, ver, _task_snapshot(merged), by, ts))
                    if "criteria" in diff:
                        _sync_criteria(conn, tid, t["criteria"])
                    if "assignee" in diff:
                        _sync_assignees(conn, tid, t["assignee"])
                elif old["position"] != pos:
                    conn.execute("UPDATE tasks SET position=?, rev=rev+1 WHERE id=?", (pos, tid))
            else:
                cur = conn.execute(
                    f"INSERT INTO tasks (project_id, stage, position, version_no, updated_at{''.join(', ' + c for c in cols)})"
                    f" VALUES (?,?,?,1,?{',?' * len(cols)})", (pid, stage, pos, ts, *[t[c] for c in cols]))
                conn.execute("INSERT INTO task_versions (task_id, version_no, data, changed_by, created_at) VALUES (?,1,?,?,?)",
                             (cur.lastrowid, _task_snapshot({c: t[c] for c in cols}), by, ts))
                if t.get("criteria"):
                    _sync_criteria(conn, cur.lastrowid, t["criteria"])
                if t.get("assignee"):
                    _sync_assignees(conn, cur.lastrowid, t["assignee"])
        _sync_links(conn, pid, stage)


def update_task(task_id, by="組長", expected_rev=None, *, connection=None, **fields):
    """修改單一任務。任務內容（名稱、標準、負責人等）有變就多一個版本，狀態這類追蹤欄位不算新版本。
    expected_rev 是讀取時的版本，給了就先檢查，被改過就不寫入（S5）。"""
    with (connect() if connection is None else nullcontext(connection)) as conn:
        if expected_rev is not None:
            conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not old:
            return
        old = dict(old)
        if expected_rev is not None and old["rev"] != int(expected_rev):
            from core.tx import StaleWrite
            raise StaleWrite("這個任務在你讀取之後已經被修改，這次沒有儲存。請重新載入後再改。")
        cols = ", ".join(f"{k}=?" for k in fields)
        content = [k for k in fields if k in TASK_FIELDS and old.get(k) != fields[k]]
        extra, params = "", []
        if content:
            extra, params = ", version_no=version_no+1, updated_at=?", [now()]
        conn.execute(f"UPDATE tasks SET {cols}{extra}, rev=rev+1 WHERE id=?", (*fields.values(), *params, task_id))
        if content:
            conn.execute("INSERT INTO task_versions (task_id, version_no, data, changed_by, created_at) VALUES (?,?,?,?,?)",
                         (task_id, old["version_no"] + 1, _task_snapshot({**old, **fields}), by, now()))
        if "goal_refs" in fields or "depends_on" in fields:
            _sync_links(conn, old["project_id"], old["stage"], task_ids={task_id})
        if "criteria" in fields and fields["criteria"] != old.get("criteria"):
            _sync_criteria(conn, task_id, fields["criteria"])
        if "assignee" in fields and fields["assignee"] != old.get("assignee"):
            _sync_assignees(conn, task_id, fields["assignee"])


def task_history(task_id):
    return query("SELECT * FROM task_versions WHERE task_id=? ORDER BY version_no", (task_id,))


# ---------- 組員成果 ----------
def add_submission(**f):
    f.setdefault("created_at", now())
    cols = ", ".join(f)
    return execute(f"INSERT INTO submissions ({cols}) VALUES ({','.join('?' * len(f))})", tuple(f.values()))


def list_submissions(pid, stage):
    return query("SELECT * FROM submissions WHERE project_id=? AND stage=? ORDER BY id DESC", (pid, stage))


def get_submission(sid):
    rows = query("SELECT * FROM submissions WHERE id=?", (sid,))
    return rows[0] if rows else None


def update_submission(sid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    execute(f"UPDATE submissions SET {cols} WHERE id=?", (*fields.values(), sid))


def claim_submission(sid, from_status="待審核", to_status="審核中"):
    """把成果標成審核中。同時有兩次重跑時，只有搶到的那一次會真的去審核，不會重複花模型額度。"""
    with connect() as conn:
        cur = conn.execute("UPDATE submissions SET status=? WHERE id=? AND status=?", (to_status, sid, from_status))
        return cur.rowcount == 1


def leader_name(pid):
    for m in list_members(pid):
        if m["role"] == "組長":
            return m["name"]
    return "組長"


def member_names(pid):
    return [m["name"] for m in list_members(pid) if m["role"] != "組長"]


def list_logs(pid=None):
    if pid:
        return query("SELECT * FROM logs WHERE project_id=? ORDER BY id DESC", (pid,))
    return query("SELECT * FROM logs ORDER BY id DESC")


# ---------- 進度追蹤 ----------
def add_snapshot(pid, stage, as_of, data, simulated=False):
    return execute("INSERT INTO progress_snapshots (project_id, stage, as_of, simulated, data, created_at) VALUES (?,?,?,?,?,?)",
                   (pid, stage, as_of, int(simulated), json.dumps(data, ensure_ascii=False), now()))


def list_snapshots(pid, stage, simulated=None):
    sql, params = "SELECT * FROM progress_snapshots WHERE project_id=? AND stage=?", [pid, stage]
    if simulated is not None:
        sql += " AND simulated=?"
        params.append(int(simulated))
    return query(sql + " ORDER BY as_of, id", params)


def add_warning(**f):
    f.setdefault("created_at", now())
    cols = ", ".join(f)
    return execute(f"INSERT INTO warnings ({cols}) VALUES ({', '.join('?' * len(f))})", tuple(f.values()))


def list_warnings(pid, stage=None, status=None):
    sql, params = "SELECT * FROM warnings WHERE project_id=?", [pid]
    if stage:
        sql += " AND stage=?"
        params.append(stage)
    if status:
        sql += " AND status=?"
        params.append(status)
    return query(sql + " ORDER BY id DESC", params)


def update_warning(wid, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    execute(f"UPDATE warnings SET {cols} WHERE id=?", (*fields.values(), wid))


def list_events():
    return query("SELECT * FROM events ORDER BY date")


def replace_events(rows):
    with connect() as conn:
        conn.execute("DELETE FROM events")
        for r in rows:
            conn.execute("INSERT INTO events (name, date, note) VALUES (?,?,?)", (r["name"], r["date"], r.get("note", "")))


def get_meta(key, default=None):
    rows = query("SELECT value FROM meta WHERE key=?", (key,))
    return rows[0]["value"] if rows else default


def set_meta(key, value):
    execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


@_as_activity
def set_document_pages(doc_id, spec, actor="組長", basis=""):
    """只使用文件的部分頁數：從原檔重新讀出文字，只留指定的頁。spec 空白代表用整份。"""
    from file_reader import read_text, select_pages
    d = query("SELECT * FROM documents WHERE id=?", (doc_id,))[0]
    full = read_text(d["filename"], file_path(d["path"]).read_bytes())
    text = select_pages(full, spec) if spec else full
    import hashlib
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    execute("UPDATE documents SET text=?, sha=?, page_range=? WHERE id=?", (text, sha, spec or None, doc_id))
    log(d["project_id"], actor, "設定文件使用的頁數", basis=basis, result=f"{d['filename']}：{spec or '整份'}", stage=d["stage"])
    return len(text)
