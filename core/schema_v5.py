"""第 5 版結構（D4 下半）：確認的執行租約與退回內容、退回紀錄對應確認、工作量依據、跨階段延續、
共同版與個人版任務包、匯出、抽籤、學期結束處理。只新增，不改第 1 到 4 版。

- confirmations 加上 lease_owner、lease_until：取得決定權的程序在租約期間獨占執行，背景對帳只處理租約過期的，
  兩個對帳程序同時執行時也只有一個能接手。完成時只有持有租約的程序能寫入結果，不會互相覆蓋
- confirmations 加上 reject_extra：拒絕時的必要內容（例如審核退回的原因分類與回覆期限）和決定一起寫入，
  中斷後可以用同一份內容補完正式紀錄。拒絕的正式處理完成時寫 executed_at（和核准相同），沒有 executed_at 的拒絕代表還沒處理完
- task_returns 加上 confirmation_id（唯一）：同一個確認只會產生一筆退回紀錄，對帳重做時不會重複
- tasks 加上 workload_basis：工作量（1 到 3）的依據，由提出的人寫，不由程式推測
- stage_links：期中延續到期末的關係（哪個目標或任務延續成哪一個），記來源與方式
- packages、package_parts：任務包。共同內容只存一份，個人版只存自己的部分（任務、方法、資源、依賴、責任），每次產生是一個新版本
- exports：匯出紀錄（範圍、格式、清單、雜湊值、檔案位置），不重跑模型，不代為寄送
- lottery_draws：抽籤（候選人、亂數種子、結果），結果經確認才寫入分工
- retention_runs：學期結束的刪除或去識別（預覽內容、確認、處理結果）
"""

ADD_COLUMNS = [
    ("confirmations", "lease_owner", "TEXT"),
    ("confirmations", "lease_until", "TEXT"),
    ("confirmations", "reject_extra", "TEXT"),
    ("task_returns", "confirmation_id", "INTEGER REFERENCES confirmations(id)"),
    ("tasks", "workload_basis", "TEXT"),
]

NEW_TABLES = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_returns_confirmation ON task_returns(confirmation_id) WHERE confirmation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_confirmations_unfinished ON confirmations(status, executed_at);

CREATE TABLE IF NOT EXISTS stage_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    from_stage TEXT NOT NULL,
    to_stage TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('目標', '任務')),
    from_id INTEGER NOT NULL,
    to_id INTEGER NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('延續', '修改後延續')),
    note TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (from_stage <> to_stage),
    UNIQUE (kind, to_id)
);

CREATE TABLE IF NOT EXISTS packages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    stage TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    common TEXT NOT NULL,           -- JSON：共同內容（題目、目標、共同規則、時程、共同任務），只存一份
    basis_hash TEXT NOT NULL,       -- 產生時的目標、任務、規則內容雜湊，用來判斷任務包是否已經過時
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, stage, version_no)
);

CREATE TABLE IF NOT EXISTS package_parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    package_id INTEGER NOT NULL REFERENCES packages(id) ON DELETE RESTRICT,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE RESTRICT,
    personal TEXT NOT NULL,         -- JSON：自己的任務、方法、資源、依賴、責任（不重複共同內容）
    UNIQUE (package_id, member_id)
);

CREATE TABLE IF NOT EXISTS exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    scope TEXT NOT NULL CHECK (scope IN ('任務包', '專題摘要', '成果版本')),
    stage TEXT,
    target_ids TEXT,                -- JSON：指定的任務包、成員或版本編號
    format TEXT NOT NULL CHECK (format IN ('docx', 'zip')),
    mode TEXT NOT NULL CHECK (mode IN ('全部', '變更')),
    since_rev INTEGER,
    status TEXT NOT NULL DEFAULT '待產生' CHECK (status IN ('待產生', '完成', '失敗')),
    manifest TEXT,                  -- JSON：檔案清單、來源版本、雜湊值
    rel_path TEXT,
    sha256 TEXT,
    size INTEGER,
    error TEXT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    CHECK (status <> '完成' OR (rel_path IS NOT NULL AND sha256 IS NOT NULL)),
    CHECK (status <> '失敗' OR length(trim(coalesce(error, ''))) > 0)
);

CREATE TABLE IF NOT EXISTS lottery_draws (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    stage TEXT NOT NULL,
    task_ids TEXT NOT NULL,         -- JSON
    candidates TEXT NOT NULL,       -- JSON：參加抽籤的成員編號
    seed TEXT NOT NULL,             -- 亂數種子（公開，任何人都可以重算結果）
    result TEXT NOT NULL,           -- JSON：{任務編號: 成員編號}
    confirmation_id INTEGER REFERENCES confirmations(id) ON DELETE RESTRICT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS retention_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    mode TEXT NOT NULL CHECK (mode IN ('去識別', '刪除附件與檔案')),
    preview TEXT NOT NULL,          -- JSON：會處理的資料表、筆數、檔案、備份
    confirmation_id INTEGER REFERENCES confirmations(id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT '待確認' CHECK (status IN ('待確認', '處理中', '完成', '失敗')),
    result TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
"""

APPEND_ONLY_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS trg_stage_links_fixed BEFORE UPDATE ON stage_links
BEGIN
    SELECT RAISE(ABORT, '跨階段延續紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_packages_fixed BEFORE UPDATE ON packages
BEGIN
    SELECT RAISE(ABORT, '任務包版本不能修改，要更新請產生新版本');
END;
CREATE TRIGGER IF NOT EXISTS trg_package_parts_fixed BEFORE UPDATE ON package_parts
BEGIN
    SELECT RAISE(ABORT, '任務包版本不能修改，要更新請產生新版本');
END;
CREATE TRIGGER IF NOT EXISTS trg_lottery_fixed BEFORE UPDATE OF task_ids, candidates, seed, result ON lottery_draws
BEGIN
    SELECT RAISE(ABORT, '抽籤結果不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_exports_done BEFORE UPDATE ON exports
WHEN OLD.status IN ('完成', '失敗')
BEGIN
    SELECT RAISE(ABORT, '已經結束的匯出不能修改，要重新匯出請建立新的');
END;
CREATE TRIGGER IF NOT EXISTS trg_task_returns_confirmation_once BEFORE UPDATE OF confirmation_id ON task_returns
WHEN OLD.confirmation_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, '退回紀錄對應的確認不能更換');
END;
"""

MIN_WRITER = 5
