"""第 6 版結構（D5）：檔案操作日誌、記憶與規則分開、偏好、Skills 版本、外部平台授權、文獻查證紀錄。只新增，不改第 1 到 5 版。

- retention_file_ops：學期結束處理的檔案操作日誌（刪除、改名、刪除索引）。資料庫先寫好日誌再動檔案，
  每個檔案一筆，記下結果與錯誤，失敗可以重試，程序中斷後依日誌對帳。全部完成並核對沒有殘留，處理紀錄才是完成
- retention_runs 加上 db_done_at（資料庫處理完成時間）、file_phase（檔案階段）、執行租約（避免兩個程序同時處理檔案）
- memory_items、memory_versions：記憶（組長偏好、專題脈絡、事實），和寫作規則分開存放。每次變動留版本
- preferences、preference_history：介面與通知偏好（鍵值），變動留紀錄
- skills、skill_versions：Skill 有版本與適用範圍。候選版本要先在隔離環境測試並記錄結果，組長核准才啟用，可以回到前一版
- integrations、integration_events：外部平台的技術審查、授權狀態與使用紀錄。不存任何權杖或密碼（只記「已設定」與設定位置）
- literature_checks：文獻查證。存在、書目正確、內容支持三項分開。來源是「未查詢」或「模擬」時一律標無法判定，不偽造結果
"""

ADD_COLUMNS = [
    ("retention_runs", "db_done_at", "TEXT"),
    ("retention_runs", "file_phase", "TEXT CHECK (file_phase IS NULL OR file_phase IN ('待處理', '處理中', '部分失敗', '完成'))"),
    ("retention_runs", "lease_owner", "TEXT"),
    ("retention_runs", "lease_until", "TEXT"),
]

NEW_TABLES = """
CREATE TABLE IF NOT EXISTS retention_file_ops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES retention_runs(id) ON DELETE RESTRICT,
    seq INTEGER NOT NULL,
    op TEXT NOT NULL CHECK (op IN ('刪除', '改名', '刪除索引')),
    kind TEXT NOT NULL,             -- 附件、成果檔、匯出檔、文件、檢索索引
    src_rel TEXT,                   -- 完成後清掉（路徑裡可能有姓名），只留雜湊值
    dst_rel TEXT,
    path_sha TEXT,                  -- 原路徑的雜湊值（稽核用）
    upload_id INTEGER REFERENCES uploads(id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT '待處理' CHECK (status IN ('待處理', '完成', '失敗')),
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    done_at TEXT,
    UNIQUE (run_id, seq),
    CHECK (op <> '改名' OR dst_rel IS NOT NULL),
    CHECK (op = '刪除索引' OR src_rel IS NOT NULL OR status = '完成'),
    CHECK (status <> '失敗' OR length(trim(coalesce(error, ''))) > 0)
);
CREATE INDEX IF NOT EXISTS idx_retention_ops_run ON retention_file_ops(run_id, status);

CREATE TABLE IF NOT EXISTS memory_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL CHECK (scope IN ('全域', '專題')),
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL CHECK (kind IN ('偏好', '脈絡', '事實')),
    content TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('組長輸入', '對話', '匯入')),
    source_ref TEXT,                -- 例如 message:12（對話來源）
    status TEXT NOT NULL DEFAULT '有效' CHECK (status IN ('有效', '停用')),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 0,
    CHECK ((scope = '專題') = (project_id IS NOT NULL)),
    CHECK (length(trim(content)) > 0)
);
CREATE TABLE IF NOT EXISTS memory_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER NOT NULL REFERENCES memory_items(id) ON DELETE RESTRICT,
    version_no INTEGER NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL,
    change TEXT NOT NULL CHECK (change IN ('建立', '修改', '停用', '恢復')),
    changed_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (memory_id, version_no)
);

CREATE TABLE IF NOT EXISTS preferences (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,            -- JSON
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS preference_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT,
    scope TEXT NOT NULL DEFAULT '{}',   -- JSON：適用的課程、作業形式
    active_version INTEGER,             -- 目前啟用的版本號，null 代表停用
    created_at TEXT NOT NULL,
    rev INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS skill_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE RESTRICT,
    version_no INTEGER NOT NULL,
    content TEXT NOT NULL,
    content_sha TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('內建', '組長修改', 'Agent歸納')),
    evidence TEXT,                      -- JSON：依據（例如歷史作品、組長修改紀錄）
    test_result TEXT,                   -- JSON：隔離測試結果
    tested_at TEXT,
    status TEXT NOT NULL DEFAULT '候選' CHECK (status IN ('候選', '測試通過', '測試未通過', '已核准', '已退役')),
    approved_by TEXT,
    approved_at TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (skill_id, version_no),
    CHECK (status <> '已核准' OR (approved_by IS NOT NULL AND tested_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS integrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL UNIQUE,
    mode TEXT NOT NULL DEFAULT '未授權' CHECK (mode IN ('未授權', '模擬', '已授權', '已撤銷')),
    scopes TEXT NOT NULL DEFAULT '[]',  -- JSON：已授權的動作（例如唯讀）
    credential_state TEXT NOT NULL DEFAULT '未設定' CHECK (credential_state IN ('未設定', '已設定')),
    credential_hint TEXT,               -- 設定的位置說明（例如 .env 的變數名稱），不存值
    review TEXT NOT NULL,               -- JSON：技術審查（端點、傳送的資料、費用、權限、風險）
    authorized_by TEXT,
    authorized_at TEXT,
    revoked_at TEXT,
    last_check_at TEXT,
    last_check_result TEXT,
    rev INTEGER NOT NULL DEFAULT 0,
    CHECK (mode <> '已授權' OR (authorized_by IS NOT NULL AND authorized_at IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS integration_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- 審查、授權、撤銷、模擬測試、讀取、拒絕
    detail TEXT,
    simulated INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS literature_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    entry_seq INTEGER NOT NULL,
    entry_text TEXT NOT NULL,
    existence TEXT NOT NULL CHECK (existence IN ('無法判定', '找得到', '找不到')),
    bibliographic TEXT NOT NULL CHECK (bibliographic IN ('無法判定', '相符', '不符')),
    support TEXT NOT NULL CHECK (support IN ('無法判定', '支持', '不支持', '部分支持')),
    source TEXT NOT NULL,               -- 未查詢、模擬、或實際服務名稱
    simulated INTEGER NOT NULL DEFAULT 0,
    evidence TEXT,
    checked_by TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    CHECK (source NOT IN ('未查詢', '模擬') OR (existence = '無法判定' AND bibliographic = '無法判定' AND support = '無法判定'))
);
"""

APPEND_ONLY_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS trg_retention_ops_fixed BEFORE UPDATE OF run_id, seq, op, kind, dst_rel, path_sha, upload_id ON retention_file_ops
BEGIN
    SELECT RAISE(ABORT, '檔案操作日誌的內容不能修改，只能更新結果');
END;
CREATE TRIGGER IF NOT EXISTS trg_retention_ops_src BEFORE UPDATE OF src_rel ON retention_file_ops
WHEN NEW.src_rel IS NOT OLD.src_rel AND (NEW.src_rel IS NOT NULL OR NEW.status <> '完成')
BEGIN
    SELECT RAISE(ABORT, '原路徑只能在操作完成後清除');
END;
CREATE TRIGGER IF NOT EXISTS trg_retention_ops_done BEFORE UPDATE OF status ON retention_file_ops
WHEN OLD.status = '完成' AND NEW.status <> '完成'
BEGIN
    SELECT RAISE(ABORT, '已完成的檔案操作不能改回未完成');
END;
CREATE TRIGGER IF NOT EXISTS trg_memory_versions_fixed BEFORE UPDATE ON memory_versions
BEGIN
    SELECT RAISE(ABORT, '記憶版本紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_memory_no_delete BEFORE DELETE ON memory_items
BEGIN
    SELECT RAISE(ABORT, '記憶不能直接刪除，請停用（學期結束的刪除用維護程序）');
END;
CREATE TRIGGER IF NOT EXISTS trg_preference_history_fixed BEFORE UPDATE ON preference_history
BEGIN
    SELECT RAISE(ABORT, '偏好紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_skill_versions_content BEFORE UPDATE OF content, content_sha, version_no, skill_id ON skill_versions
BEGIN
    SELECT RAISE(ABORT, 'Skill 版本內容不能修改，要改請建立新版本');
END;
CREATE TRIGGER IF NOT EXISTS trg_skill_active_approved BEFORE UPDATE OF active_version ON skills
WHEN NEW.active_version IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM skill_versions WHERE skill_id = NEW.id AND version_no = NEW.active_version AND status = '已核准')
BEGIN
    SELECT RAISE(ABORT, '只能啟用已經測試並核准的 Skill 版本');
END;
CREATE TRIGGER IF NOT EXISTS trg_integration_events_fixed BEFORE UPDATE ON integration_events
BEGIN
    SELECT RAISE(ABORT, '平台使用紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_literature_fixed BEFORE UPDATE ON literature_checks
BEGIN
    SELECT RAISE(ABORT, '查證紀錄不能修改，重新查證請新增一筆');
END;
"""

MIN_WRITER = 6
