"""第 4 版結構（D4）：文件附件、修改副本與修訂明細、規則版本、階段凍結。只新增，不改第 1 到 3 版。

- uploads：上傳的檔案（專題預覽、對話附件、課程文件）。存在資料資料夾的 uploads 底下，只記相對路徑與雜湊值。
  擷取的文字存在這裡，給規則辨識、對話情境與資料來源比對使用。學期結束刪除時要連同這裡一起處理
- message_attachments：哪一則訊息附了哪些檔案。訊息與附件同一個交易寫入
- revisions、revision_items：Agent 修改副本。原件不改，修改後是同一個成果的新版本（based_on_id 指向原版），
  每一處修改（取代、新增）都有一筆明細，包含沒有套用的原因。修改副本會排一件重新審核的工作
- rule_versions：寫作規則每次變動留一份快照，可以回滾到某一版（回滾本身也是一筆新的版本，不刪舊紀錄）
- stage_freezes：階段正式版本凍結（期中結束時）。凍結後這個階段的目標、任務、成果版本不能再改，
  期末是新的階段，要延續的內容在期末重新建立並記錄來源
"""

ADD_COLUMNS = [
    ("deliverable_versions", "uploaded_by", "TEXT"),   # 實際操作上傳的人（作者 author 是成果的作者，兩者可能不同）
]

NEW_TABLES = """
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    purpose TEXT NOT NULL CHECK (purpose IN ('專題預覽', '對話附件', '課程文件')),
    rel_path TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    ext TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (size > 0),
    sha256 TEXT NOT NULL,
    text TEXT,                      -- 擷取的文字
    text_status TEXT NOT NULL CHECK (text_status IN ('已擷取', '無法讀取')),
    text_note TEXT,                 -- 無法讀取的原因
    document_id INTEGER,            -- 轉成課程文件後的 documents.id（舊表，沒有外鍵）
    uploaded_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    removed_at TEXT,                -- 學期結束刪除或組長移除：檔案刪掉，文字清空，紀錄保留
    CHECK (rel_path NOT LIKE '/%' AND rel_path NOT LIKE '%..%' AND rel_path NOT LIKE '%:%'),
    CHECK (text_status = '已擷取' OR length(trim(coalesce(text_note, ''))) > 0)
);
CREATE INDEX IF NOT EXISTS idx_uploads_project ON uploads(project_id, purpose);

CREATE TABLE IF NOT EXISTS message_attachments (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE RESTRICT,
    upload_id INTEGER NOT NULL REFERENCES uploads(id) ON DELETE RESTRICT,
    PRIMARY KEY (message_id, upload_id)
);

CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    to_version_id INTEGER NOT NULL UNIQUE REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    method TEXT NOT NULL CHECK (method IN ('Word追蹤修訂', '文字修改')),
    review_id INTEGER REFERENCES reviews(id) ON DELETE RESTRICT,   -- 依據哪一次審核
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,         -- 修改副本的重新審核
    requested_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    CHECK (from_version_id <> to_version_id)
);

CREATE TABLE IF NOT EXISTS revision_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    revision_id INTEGER NOT NULL REFERENCES revisions(id) ON DELETE RESTRICT,
    seq INTEGER NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('取代', '新增')),
    original TEXT NOT NULL,
    revised TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('已套用', '沒有套用')),
    reason TEXT,
    basis TEXT,                     -- 依據：審核項目、風格建議或組長的說明
    review_item_id INTEGER REFERENCES review_items(id) ON DELETE RESTRICT,
    style_suggestion_id INTEGER REFERENCES style_suggestions(id) ON DELETE RESTRICT,
    UNIQUE (revision_id, seq),
    CHECK (status = '已套用' OR length(trim(coalesce(reason, ''))) > 0)
);

CREATE TABLE IF NOT EXISTS rule_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER NOT NULL,       -- rules 是舊表，沒有外鍵。規則被刪除後版本紀錄仍保留，可以回滾還原
    version_no INTEGER NOT NULL,
    snapshot TEXT,                  -- JSON：這一版的內容。刪除時是 null
    change TEXT NOT NULL CHECK (change IN ('建立', '修改', '刪除', '回滾', '既有')),
    changed_by TEXT NOT NULL,
    rollback_to INTEGER REFERENCES rule_versions(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    UNIQUE (rule_id, version_no),
    CHECK ((change = '刪除') = (snapshot IS NULL)),
    CHECK ((change = '回滾') = (rollback_to IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS stage_freezes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    stage TEXT NOT NULL,
    snapshot TEXT NOT NULL,         -- JSON：凍結時的目標、任務、成果版本編號與雜湊值
    confirmation_id INTEGER REFERENCES confirmations(id) ON DELETE RESTRICT,
    frozen_by TEXT NOT NULL,
    frozen_at TEXT NOT NULL,
    UNIQUE (project_id, stage)
);
"""

APPEND_ONLY_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS trg_message_attachments_fixed BEFORE UPDATE ON message_attachments
BEGIN
    SELECT RAISE(ABORT, '訊息附件紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_message_attachments_no_delete BEFORE DELETE ON message_attachments
BEGIN
    SELECT RAISE(ABORT, '訊息附件紀錄不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_uploads_project_once BEFORE UPDATE OF project_id ON uploads
WHEN OLD.project_id IS NOT NULL AND NEW.project_id IS NOT OLD.project_id
BEGIN
    SELECT RAISE(ABORT, '附件已經屬於一個專題，不能改到別的專題');
END;
CREATE TRIGGER IF NOT EXISTS trg_uploads_fixed BEFORE UPDATE OF purpose, rel_path, original_name, sha256, size, uploaded_by, created_at ON uploads
BEGIN
    SELECT RAISE(ABORT, '上傳紀錄的來源資訊不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_uploads_no_delete BEFORE DELETE ON uploads
BEGIN
    SELECT RAISE(ABORT, '上傳紀錄不能刪除（移除檔案請用移除功能，紀錄保留）');
END;
CREATE TRIGGER IF NOT EXISTS trg_revisions_fixed BEFORE UPDATE OF from_version_id, to_version_id, method, review_id, requested_by, created_at ON revisions
BEGIN
    SELECT RAISE(ABORT, '修改副本紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_revisions_job_once BEFORE UPDATE OF job_id ON revisions
WHEN OLD.job_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, '重新審核的工作已經記錄，不能更換');
END;
CREATE TRIGGER IF NOT EXISTS trg_revisions_no_delete BEFORE DELETE ON revisions
BEGIN
    SELECT RAISE(ABORT, '修改副本紀錄不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_revision_same_deliverable BEFORE INSERT ON revisions
WHEN (SELECT deliverable_id FROM deliverable_versions WHERE id = NEW.from_version_id)
  <> (SELECT deliverable_id FROM deliverable_versions WHERE id = NEW.to_version_id)
  OR (SELECT based_on_id FROM deliverable_versions WHERE id = NEW.to_version_id) IS NOT NEW.from_version_id
BEGIN
    SELECT RAISE(ABORT, '修改副本要是同一個成果、以原版為基礎的新版本');
END;
CREATE TRIGGER IF NOT EXISTS trg_revision_items_fixed BEFORE UPDATE ON revision_items
BEGIN
    SELECT RAISE(ABORT, '修訂明細不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_revision_items_no_delete BEFORE DELETE ON revision_items
BEGIN
    SELECT RAISE(ABORT, '修訂明細不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_rule_versions_fixed BEFORE UPDATE ON rule_versions
BEGIN
    SELECT RAISE(ABORT, '規則版本紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_rule_versions_no_delete BEFORE DELETE ON rule_versions
BEGIN
    SELECT RAISE(ABORT, '規則版本紀錄不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_stage_freezes_fixed BEFORE UPDATE ON stage_freezes
BEGIN
    SELECT RAISE(ABORT, '凍結紀錄不能修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_stage_freezes_no_delete BEFORE DELETE ON stage_freezes
BEGIN
    SELECT RAISE(ABORT, '凍結紀錄不能刪除');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_goals_insert BEFORE INSERT ON goals
WHEN EXISTS (SELECT 1 FROM stage_freezes WHERE project_id = NEW.project_id AND stage = NEW.stage)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，目標不能再修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_goals_update BEFORE UPDATE ON goals
WHEN EXISTS (SELECT 1 FROM stage_freezes WHERE project_id = OLD.project_id AND stage = OLD.stage)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，目標不能再修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_goals_delete BEFORE DELETE ON goals
WHEN EXISTS (SELECT 1 FROM stage_freezes WHERE project_id = OLD.project_id AND stage = OLD.stage)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，目標不能再修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_tasks_insert BEFORE INSERT ON tasks
WHEN EXISTS (SELECT 1 FROM stage_freezes WHERE project_id = NEW.project_id AND stage = NEW.stage)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，任務不能再修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_tasks_update BEFORE UPDATE ON tasks
WHEN EXISTS (SELECT 1 FROM stage_freezes WHERE project_id = OLD.project_id AND stage = OLD.stage)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，任務不能再修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_tasks_delete BEFORE DELETE ON tasks
WHEN EXISTS (SELECT 1 FROM stage_freezes WHERE project_id = OLD.project_id AND stage = OLD.stage)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，任務不能再修改');
END;
CREATE TRIGGER IF NOT EXISTS trg_frozen_versions_insert BEFORE INSERT ON deliverable_versions
WHEN EXISTS (SELECT 1 FROM deliverables d JOIN stages s ON s.id = d.stage_id
             JOIN stage_freezes f ON f.project_id = s.project_id AND f.stage = s.stage WHERE d.id = NEW.deliverable_id)
BEGIN
    SELECT RAISE(ABORT, '這個階段已經凍結，不能再新增成果版本');
END;
"""

MIN_WRITER = 4
