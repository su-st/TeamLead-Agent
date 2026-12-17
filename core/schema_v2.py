"""第 2 版結構（D2，方案 C）：在第 1 版之上新增，不改寫第 1 版的定義。

新增的資料都只有一個權威來源：
- review_marks：組長對審核項目或風格建議的處理（採納、拒絕、調整後採用、誤判、未決）。和驗收判斷、更正分開
- missed_issues：組長回報的漏報，可以連到對應的驗收更正
- style_suggestions：審核時依寫作規則提出的風格建議（附加內容，不是驗收結果）
- version_sections：成果版本切成的段落，以及每段對應到哪個任務、是誰對應的
- task_returns：組長真的把任務退回給負責人（產生退回草稿不算），含原因分類與回覆期限
- evaluation_events：五項成效指標的事件，由實際操作自動記錄，資料類型（真實、歷史、控制、模擬）分開
- notifications：通知的發送紀錄，送出、平台接受、已讀分開，去重鍵避免重複發送
- jobs 加上租約、心跳、執行者、checkpoint、取消請求，給持久 worker 使用
- agent_events 加上去重鍵
- members 加上別名（暱稱、英文名），給去識別使用
- model_calls 加上資料來源追蹤：宣告的來源、展開到原始資料的來源、輸出的雜湊指紋（不存內容）。
  模型輸出被摘要、改寫、擷取後再送出時，閘道可以追回原始資料重新檢查授權
- 驗收結果不再接受「不適用」（決策 DEC-04：正式驗收只有已達成、未達成、無法判定三種）。舊資料保留不動
"""

ADD_COLUMNS = [
    ("members", "aliases", "TEXT"),                 # JSON 陣列，例如 ["小明", "Ming"]
    ("jobs", "lease_until", "TEXT"),                # 執行者持有這件工作到這個時間，過期代表執行者可能已中斷
    ("jobs", "heartbeat_at", "TEXT"),
    ("jobs", "worker", "TEXT"),
    ("jobs", "checkpoint", "TEXT"),                 # JSON：已完成的步驟，重啟後從這裡接續
    ("jobs", "cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "run_after", "TEXT"),                  # 自動重試的等待時間（有上限的退避）
    ("reviews", "job_id", "INTEGER REFERENCES jobs(id)"),  # 哪件工作產生的審核，中斷後接續時用來對帳，避免重複審核
    ("agent_events", "dedup_key", "TEXT"),
    # 模型呼叫的資料來源追蹤（不存內容）：呼叫端宣告的來源、展開後的原始來源、所屬專題、輸出的雜湊指紋
    ("model_calls", "project_id", "INTEGER REFERENCES projects(id)"),
    ("model_calls", "declared_sources", "TEXT"),
    ("model_calls", "resolved_sources", "TEXT"),
    ("model_calls", "output_fingerprint", "TEXT"),
]

NEW_TABLES = """
CREATE TABLE IF NOT EXISTS style_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE RESTRICT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    task_id INTEGER REFERENCES tasks(id) ON DELETE RESTRICT,
    rule_text TEXT,                 -- 依據的寫作規則
    location TEXT,
    original TEXT,
    suggestion TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_marks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_item_id INTEGER REFERENCES review_items(id) ON DELETE RESTRICT,
    style_suggestion_id INTEGER REFERENCES style_suggestions(id) ON DELETE RESTRICT,
    mark TEXT NOT NULL CHECK (mark IN ('採納', '拒絕', '調整後採用', '誤判', '未決')),
    note TEXT,
    adjusted_text TEXT,             -- 調整後採用時，實際採用的內容
    supersedes_id INTEGER REFERENCES review_marks(id) ON DELETE RESTRICT,
    marked_by TEXT NOT NULL,
    marked_at TEXT NOT NULL,
    CHECK ((review_item_id IS NULL) <> (style_suggestion_id IS NULL)),
    CHECK (mark <> '調整後採用' OR length(trim(coalesce(adjusted_text, note, ''))) > 0),
    CHECK (mark <> '誤判' OR length(trim(coalesce(note, ''))) > 0)
);
CREATE INDEX IF NOT EXISTS idx_review_marks_item ON review_marks(review_item_id);
CREATE INDEX IF NOT EXISTS idx_review_marks_style ON review_marks(style_suggestion_id);

CREATE TABLE IF NOT EXISTS missed_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    criterion_id INTEGER REFERENCES acceptance_criteria(id) ON DELETE RESTRICT,
    description TEXT NOT NULL CHECK (length(trim(description)) > 0),
    evidence TEXT,
    correction_id INTEGER REFERENCES acceptance_results(id) ON DELETE RESTRICT,
    reported_by TEXT NOT NULL,
    reported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS version_sections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    seq INTEGER NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    task_id INTEGER REFERENCES tasks(id) ON DELETE RESTRICT,
    mapped_by TEXT NOT NULL CHECK (mapped_by IN ('程式', 'Agent', '組長', '未對應')),
    created_at TEXT NOT NULL,
    UNIQUE (version_id, seq)
);

CREATE TABLE IF NOT EXISTS task_returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    version_id INTEGER REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    category TEXT NOT NULL CHECK (category IN ('偏題', '缺漏', '其他')),
    note TEXT,
    reply_due TEXT,
    returned_by TEXT NOT NULL,
    returned_at TEXT NOT NULL,
    closed_at TEXT,
    close_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_returns_task ON task_returns(task_id);

CREATE TABLE IF NOT EXISTS evaluation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    metric TEXT NOT NULL CHECK (metric IN ('理解一致', '風險預警', '檢查正確', '建議採用', '退回')),
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    subject_kind TEXT NOT NULL,     -- 例如 目標確認、預警、審核項目、風格建議、任務
    subject_id INTEGER,
    subject_version TEXT,
    outcome TEXT NOT NULL,          -- 依指標定義，例如 直接確認、修正後確認、重新產生、確認需修改、誤判、漏報、直接採納
    data_type TEXT NOT NULL CHECK (data_type IN ('真實', '歷史', '控制', '模擬')),
    source TEXT NOT NULL,           -- 產生這筆事件的操作
    detail TEXT,
    supersedes_id INTEGER REFERENCES evaluation_events(id) ON DELETE RESTRICT,
    dedup_key TEXT UNIQUE,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eval_metric ON evaluation_events(metric, project_id);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES agent_events(id) ON DELETE RESTRICT,
    channel TEXT NOT NULL CHECK (channel IN ('LINE', 'Windows')),
    status TEXT NOT NULL DEFAULT '待發送' CHECK (status IN ('待發送', '平台已接受', '失敗', '略過', '結果不明')),
    dedup_key TEXT NOT NULL UNIQUE,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    read_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_events_dedup ON agent_events(dedup_key) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, lease_until);

CREATE TRIGGER IF NOT EXISTS trg_results_no_na BEFORE INSERT ON acceptance_results
WHEN NEW.result = '不適用'
BEGIN
    SELECT RAISE(ABORT, '正式驗收只有已達成、未達成、無法判定三種，「不適用」已停用');
END;

CREATE TRIGGER IF NOT EXISTS trg_style_same_version BEFORE INSERT ON style_suggestions
WHEN (SELECT version_id FROM reviews WHERE id = NEW.review_id) <> NEW.version_id
BEGIN
    SELECT RAISE(ABORT, '風格建議要屬於同一次審核的成果版本');
END;

CREATE TRIGGER IF NOT EXISTS trg_marks_supersede_same_target BEFORE INSERT ON review_marks
WHEN NEW.supersedes_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM review_marks m WHERE m.id = NEW.supersedes_id
    AND m.review_item_id IS NEW.review_item_id AND m.style_suggestion_id IS NEW.style_suggestion_id)
BEGIN
    SELECT RAISE(ABORT, '更正的標記要針對同一個項目');
END;

CREATE TRIGGER IF NOT EXISTS trg_returns_close_once BEFORE UPDATE ON task_returns
WHEN OLD.closed_at IS NOT NULL OR NEW.task_id <> OLD.task_id OR NEW.category <> OLD.category
  OR NEW.returned_at <> OLD.returned_at OR NEW.returned_by <> OLD.returned_by
BEGIN
    SELECT RAISE(ABORT, '退回紀錄只能結案一次，原本的內容不能修改');
END;

CREATE TRIGGER IF NOT EXISTS trg_missed_same_project BEFORE INSERT ON missed_issues
WHEN (SELECT d.project_id FROM deliverable_versions v JOIN deliverables d ON d.id = v.deliverable_id WHERE v.id = NEW.version_id)
  <> (SELECT project_id FROM tasks WHERE id = NEW.task_id)
BEGIN
    SELECT RAISE(ABORT, '漏報的成果與任務要屬於同一個專題');
END;

CREATE TRIGGER IF NOT EXISTS trg_notifications_status BEFORE UPDATE OF status ON notifications
WHEN NOT ((OLD.status = '待發送' AND NEW.status IN ('平台已接受', '失敗', '略過', '結果不明'))
       OR (OLD.status = '失敗' AND NEW.status IN ('待發送', '略過') AND OLD.attempts < OLD.max_attempts)
       OR (OLD.status = '結果不明' AND NEW.status IN ('平台已接受', '略過'))
       OR OLD.status = NEW.status)
BEGIN
    SELECT RAISE(ABORT, '通知狀態不能這樣轉換（結果不明的通知不會自動重送，避免重複發送）');
END;
"""

# 只新增、不能刪除，部分欄位也不能改
APPEND_ONLY = ["review_marks", "missed_issues", "style_suggestions", "evaluation_events"]
APPEND_ONLY_TRIGGERS = "\n".join(f"""
CREATE TRIGGER IF NOT EXISTS trg_{t}_no_delete BEFORE DELETE ON {t}
BEGIN
    SELECT RAISE(ABORT, '這份紀錄只能新增，不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_{t}_no_update BEFORE UPDATE ON {t}
BEGIN
    SELECT RAISE(ABORT, '這份紀錄只能新增，不能修改，要更正請新增一筆');
END;""" for t in APPEND_ONLY)

APPEND_ONLY_TRIGGERS += """
CREATE TRIGGER IF NOT EXISTS trg_version_sections_no_delete BEFORE DELETE ON version_sections
BEGIN
    SELECT RAISE(ABORT, '這份紀錄只能新增，不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_version_sections_only_mapping BEFORE UPDATE ON version_sections
WHEN NEW.version_id <> OLD.version_id OR NEW.seq <> OLD.seq OR NEW.title <> OLD.title OR NEW.text <> OLD.text
BEGIN
    SELECT RAISE(ABORT, '段落內容不能修改，只能調整對應的任務');
END;"""

MIN_WRITER = 2  # 第 2 版起，只有第 2 版以上的程式可以寫入（D1 以前的程式會被擋下）
