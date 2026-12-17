"""第 7 版結構（D6a）：評估資料的來源可以追溯。只新增，不改第 1 到 6 版。

- project_data_sources：每個專題的資料來源紀錄（真實、控制、模擬、歷史、未知），只能新增，最新一筆是目前的來源。
  新建立的專題一律先記為「未知」，程式在模擬或展示模式建立時再補一筆「模擬」。標成「真實」必須由組長填寫原因，
  不會因為沒有標示就當成真實
- task_completions.data_type：正式完成當下的執行模式（真實、模擬…）。第 7 版以前的完成紀錄是空值，代表來源未記錄，
  評估時另外列出，不推定
- project_links：專題授權給外部平台讀取的範圍（GitHub 儲存庫、OneDrive 同步資料夾、Moodle 課程）。每個專題分開，
  組長本人加入，可以停用。和「把組長小助理的程式碼上傳到 GitHub」是不同的事，這裡只記讀取專題資料的範圍
- external_intake：從外部平台讀到的項目（PR、資料夾檔案、學習平台公告與作業）與處理結果。同一個項目同一個版本只處理一次
  （避免重複讀取與重複建立送審），對應不到或有多個可能任務時記下原因，不猜
"""

SOURCE_TYPES = ("真實", "歷史", "控制", "模擬", "未知")

ADD_COLUMNS = [
    ("task_completions", "data_type", "TEXT CHECK (data_type IS NULL OR data_type IN ('真實', '歷史', '控制', '模擬'))"),
]

NEW_TABLES = """
CREATE TABLE IF NOT EXISTS project_data_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    data_type TEXT NOT NULL CHECK (data_type IN ('真實', '歷史', '控制', '模擬', '未知')),
    basis TEXT NOT NULL,            -- 判斷依據，例如 建立時未標示、模擬模式建立、組長確認、測試情境
    reason TEXT,
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL,
    CHECK (data_type <> '真實' OR length(trim(coalesce(reason, ''))) > 0)
);
CREATE INDEX IF NOT EXISTS idx_project_sources ON project_data_sources(project_id, id);

CREATE TABLE IF NOT EXISTS project_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    platform TEXT NOT NULL CHECK (platform IN ('GitHub', 'OneDrive', 'Moodle')),
    target TEXT NOT NULL,           -- GitHub：owner/repo，OneDrive：本機同步資料夾的路徑，Moodle：課程編號
    stage TEXT,
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    disabled_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_project_links_active ON project_links(project_id, platform, target) WHERE disabled_at IS NULL;

CREATE TABLE IF NOT EXISTS external_intake (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    link_id INTEGER NOT NULL REFERENCES project_links(id) ON DELETE RESTRICT,
    item_key TEXT NOT NULL,         -- 例如 pr:12、file:<路徑雜湊>、assign:345
    item_version TEXT NOT NULL,     -- 例如 PR 的 head sha、檔案的雜湊值、學習平台內容的雜湊值
    title TEXT,
    state TEXT NOT NULL CHECK (state IN ('新增', '修改', '無法讀取', '尚未同步完成', '已送審', '已匯入', '對應不到', '多個可能任務',
                                         '待組長確認', '略過')),
    task_id INTEGER REFERENCES tasks(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    note TEXT,
    simulated INTEGER NOT NULL DEFAULT 0,
    seen_at TEXT NOT NULL,
    UNIQUE (link_id, item_key, item_version)
);
"""

APPEND_ONLY_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS trg_project_sources_fixed BEFORE UPDATE ON project_data_sources
BEGIN
    SELECT RAISE(ABORT, '資料來源紀錄不能修改，要改請新增一筆');
END;
CREATE TRIGGER IF NOT EXISTS trg_project_sources_no_delete BEFORE DELETE ON project_data_sources
BEGIN
    SELECT RAISE(ABORT, '資料來源紀錄不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_project_links_fixed BEFORE UPDATE OF project_id, platform, target ON project_links
BEGIN
    SELECT RAISE(ABORT, '平台範圍不能修改，要改請停用後重新加入');
END;
CREATE TRIGGER IF NOT EXISTS trg_project_source_default AFTER INSERT ON projects
BEGIN
    INSERT INTO project_data_sources (project_id, data_type, basis, set_by, set_at)
    VALUES (NEW.id, '未知', '建立時未標示', '系統', strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'));
END;
"""

MIN_WRITER = 7
