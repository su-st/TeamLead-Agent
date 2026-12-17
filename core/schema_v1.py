"""第 1 版資料結構（批次 B）。只放 DDL，套用的步驟在 core/migrations.py。

原則：
- 舊表保留原名、加欄位，舊的 Streamlit 與新前端共用同一套表，不必兩邊同時寫。
- 新表的關聯一律加外鍵，刪除規則用 RESTRICT：有歷史紀錄的資料不能直接刪。
- 舊表新增的 uid（穩定識別碼）由觸發器自動補上，任何寫入方式都不會漏。
- 成果版本、正式驗收、進度基準這些「之後會被引用當依據」的資料，用觸發器擋住修改。
"""

# 舊表要新增的欄位：(表, 欄位, 型別)
ADD_COLUMNS = [
    ("projects", "uid", "TEXT"),
    ("projects", "rev", "INTEGER NOT NULL DEFAULT 0"),
    ("stages", "uid", "TEXT"),
    ("stages", "rev", "INTEGER NOT NULL DEFAULT 0"),
    ("stages", "position", "INTEGER"),          # 階段排序。階段名稱可以自訂、數量不限
    ("members", "uid", "TEXT"),
    ("members", "rev", "INTEGER NOT NULL DEFAULT 0"),
    ("members", "removed_at", "TEXT"),          # 移出小組的時間。不刪除，同意紀錄與歷史才不會斷掉
    ("members", "updated_at", "TEXT"),
    ("goals", "uid", "TEXT"),
    ("goals", "rev", "INTEGER NOT NULL DEFAULT 0"),
    ("goals", "position", "INTEGER"),           # 目標在清單中的順序，畫面上的 G 編號由它算出
    ("goals", "removed_at", "TEXT"),
    ("goals", "updated_at", "TEXT"),
    ("goals", "version_no", "INTEGER NOT NULL DEFAULT 1"),
    ("tasks", "uid", "TEXT"),
    ("tasks", "rev", "INTEGER NOT NULL DEFAULT 0"),
    ("tasks", "position", "INTEGER"),
    ("tasks", "removed_at", "TEXT"),
    ("tasks", "updated_at", "TEXT"),
    ("tasks", "version_no", "INTEGER NOT NULL DEFAULT 1"),
    ("tasks", "parent_task_id", "INTEGER REFERENCES tasks(id)"),  # 子任務的上層任務
]

UID_TABLES = ["projects", "stages", "members", "goals", "tasks"]

UID_TRIGGERS = "\n".join(f"""
CREATE TRIGGER IF NOT EXISTS trg_{t}_uid AFTER INSERT ON {t} WHEN NEW.uid IS NULL
BEGIN
    UPDATE {t} SET uid = lower(hex(randomblob(16))) WHERE id = NEW.id;
END;""" for t in UID_TABLES)

OLD_TABLE_INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_projects_uid ON projects(uid);
CREATE UNIQUE INDEX IF NOT EXISTS ux_stages_uid ON stages(uid);
CREATE UNIQUE INDEX IF NOT EXISTS ux_members_uid ON members(uid);
CREATE UNIQUE INDEX IF NOT EXISTS ux_goals_uid ON goals(uid);
CREATE UNIQUE INDEX IF NOT EXISTS ux_tasks_uid ON tasks(uid);
CREATE INDEX IF NOT EXISTS ix_goals_stage ON goals(project_id, stage);
CREATE INDEX IF NOT EXISTS ix_tasks_stage ON tasks(project_id, stage);
CREATE INDEX IF NOT EXISTS ix_members_project ON members(project_id);
CREATE INDEX IF NOT EXISTS ix_documents_stage ON documents(project_id, stage);
CREATE INDEX IF NOT EXISTS ix_logs_project ON logs(project_id, id);
CREATE INDEX IF NOT EXISTS ix_submissions_stage ON submissions(project_id, stage);
-- 同一階段裡，還在使用的任務編號不能重複（移除的任務不算）
CREATE UNIQUE INDEX IF NOT EXISTS ux_tasks_code ON tasks(project_id, stage, code)
    WHERE removed_at IS NULL AND code IS NOT NULL;
"""

# 舊版留下、從來沒有使用過的表（正式資料庫 0 筆）。遷移前確認四張都是空的。
# reviews、verifications 的名稱要給新結構用，所以刪掉重建。
# artifacts、versions 保留成空表（有寫入守門，沒有人能寫）：舊版程式啟動時會「不存在就建立」這兩張表，
# 保留著就不會被舊版程式重建，資料庫結構不會因為不小心開了舊版而改變。
LEGACY_UNUSED = ["reviews", "verifications", "versions", "artifacts"]
LEGACY_REBUILT = ["reviews", "verifications"]

NEW_TABLES = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    checksum TEXT NOT NULL,                      -- 結構指紋，和程式定義的不同就拒絕使用
    report TEXT                                  -- 遷移報告（JSON），只有筆數與檢查結果，沒有內容
);

-- 無法可靠對應的舊資料：不寫入、不合併、不猜，列在這裡等組長確認
CREATE TABLE IF NOT EXISTS migration_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    migration_version INTEGER NOT NULL REFERENCES schema_migrations(version) ON DELETE RESTRICT,
    table_name TEXT NOT NULL,
    row_id INTEGER,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,                        -- 只寫編號與原因，不寫組員姓名或文件內容
    status TEXT NOT NULL DEFAULT '待確認' CHECK (status IN ('待確認', '已處理', '維持現狀')),
    resolution TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_migration_issues_status ON migration_issues(status);

-- 目標與任務的每一次內容修改都留一版，正式驗收與進度基準可以指回當時的內容
CREATE TABLE IF NOT EXISTS goal_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id INTEGER NOT NULL REFERENCES goals(id) ON DELETE RESTRICT,
    version_no INTEGER NOT NULL,
    item TEXT, criteria TEXT, source TEXT, basis TEXT, status TEXT,
    changed_by TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (goal_id, version_no)
);
CREATE TABLE IF NOT EXISTS task_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    version_no INTEGER NOT NULL,
    data TEXT NOT NULL,                          -- 當時的任務內容（JSON）
    changed_by TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (task_id, version_no)
);

-- 任務對應哪些目標、依賴哪些任務：用編號（id）記，不再依清單位置
CREATE TABLE IF NOT EXISTS task_goal_links (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    goal_id INTEGER NOT NULL REFERENCES goals(id) ON DELETE RESTRICT,
    origin TEXT NOT NULL CHECK (origin IN ('舊資料', '編輯')),
    confirmed INTEGER NOT NULL DEFAULT 1,        -- 0：由舊版位置編號轉來，請組長確認
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, goal_id)
);
CREATE INDEX IF NOT EXISTS ix_task_goal_links_goal ON task_goal_links(goal_id);
CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    depends_on_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, depends_on_id),
    CHECK (task_id <> depends_on_id)
);

-- 成員資料使用同意紀錄：只新增、不修改。撤回也是新增一筆。目前狀態看最新一筆
CREATE TABLE IF NOT EXISTS member_consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE RESTRICT,
    scope TEXT NOT NULL CHECK (scope IN ('使用內容', '傳送外部模型')),
    decision TEXT NOT NULL CHECK (decision IN ('同意', '不同意', '撤回')),
    method TEXT NOT NULL,                        -- 口頭、訊息、書面、舊版勾選
    evidence TEXT,                               -- 依據說明，例如「12/1 群組訊息」
    effective_at TEXT,                           -- 實際取得同意的時間。舊資料不詳時留空，不推測
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_member_consents_member ON member_consents(member_id, scope, id);
CREATE TRIGGER IF NOT EXISTS trg_member_consents_no_update BEFORE UPDATE ON member_consents
BEGIN
    SELECT RAISE(ABORT, '同意紀錄不能修改，要變更請新增一筆（例如撤回）');
END;

-- 檔案：相對於資料資料夾的路徑與雜湊值
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    rel_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    original_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, rel_path),
    CHECK (rel_path NOT LIKE '/%' AND rel_path NOT LIKE '%..%' AND rel_path NOT LIKE '%:%')
);

-- 成果與成果版本
CREATE TABLE IF NOT EXISTS deliverables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    stage_id INTEGER NOT NULL REFERENCES stages(id) ON DELETE RESTRICT,
    name TEXT NOT NULL,
    kind TEXT,                                   -- 書面報告、簡報、程式、其他
    status TEXT NOT NULL DEFAULT '製作中' CHECK (status IN ('製作中', '已定稿', '已取消')),
    owner_member_id INTEGER REFERENCES members(id) ON DELETE RESTRICT,  -- 空白：共同成果，有值：這位成員的個別成果
    channel TEXT,                                -- 成果接收管道：上傳、資料夾、共編文件、GitHub、學習平台、對話定稿
    channel_status TEXT CHECK (channel_status IS NULL OR channel_status IN ('可以確認', '無法確認')),
    channel_checked_at TEXT,                     -- 最近一次確認接收管道的時間。沒確認過就不能說「尚未繳交」
    rev INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_deliverables_stage ON deliverables(stage_id);
CREATE TABLE IF NOT EXISTS deliverable_tasks (
    deliverable_id INTEGER NOT NULL REFERENCES deliverables(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    PRIMARY KEY (deliverable_id, task_id)
);
CREATE INDEX IF NOT EXISTS ix_deliverable_tasks_task ON deliverable_tasks(task_id);
CREATE TABLE IF NOT EXISTS deliverable_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deliverable_id INTEGER NOT NULL REFERENCES deliverables(id) ON DELETE RESTRICT,
    version_no INTEGER NOT NULL,
    file_id INTEGER REFERENCES files(id) ON DELETE RESTRICT,
    text_content TEXT,                           -- 自然語言定稿（沒有檔案、只有文字）
    source TEXT NOT NULL,                        -- 上傳、資料夾、Agent修改副本、自然語言定稿
    author TEXT,
    based_on_id INTEGER REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    legacy_submission_id INTEGER REFERENCES submissions(id) ON DELETE RESTRICT,
    sha256 TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (deliverable_id, version_no),
    CHECK (file_id IS NOT NULL OR text_content IS NOT NULL)
);
CREATE TRIGGER IF NOT EXISTS trg_deliverable_versions_frozen
BEFORE UPDATE OF deliverable_id, version_no, file_id, text_content, sha256 ON deliverable_versions
BEGIN
    SELECT RAISE(ABORT, '成果版本建立後內容不能修改，請新增一個版本');
END;

-- 審核與核驗：對應到確切的成果版本
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    reviewer TEXT NOT NULL CHECK (reviewer IN ('審核Agent', '組長')),
    model TEXT,
    status TEXT NOT NULL DEFAULT '進行中' CHECK (status IN ('進行中', '完成', '失敗')),
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_reviews_version ON reviews(version_id);
CREATE TABLE IF NOT EXISTS acceptance_criteria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    deliverable_id INTEGER REFERENCES deliverables(id) ON DELETE RESTRICT,  -- 指定由哪一份成果驗收，空白代表看這次驗收的所有成果
    position INTEGER NOT NULL,
    content TEXT NOT NULL,
    strength TEXT NOT NULL DEFAULT '待確認' CHECK (strength IN ('硬性', '偏好', '待確認')),
    source TEXT NOT NULL,                        -- 任務完成標準、組長、舊資料
    removed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_acceptance_criteria_task ON acceptance_criteria(task_id);
CREATE TRIGGER IF NOT EXISTS trg_acceptance_criteria_target BEFORE INSERT ON acceptance_criteria
WHEN NEW.deliverable_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, '指定的成果沒有對應到這個任務')
    WHERE NOT EXISTS (SELECT 1 FROM deliverable_tasks WHERE deliverable_id = NEW.deliverable_id AND task_id = NEW.task_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_acceptance_criteria_target_upd BEFORE UPDATE OF deliverable_id ON acceptance_criteria
WHEN NEW.deliverable_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, '指定的成果沒有對應到這個任務')
    WHERE NOT EXISTS (SELECT 1 FROM deliverable_tasks WHERE deliverable_id = NEW.deliverable_id AND task_id = NEW.task_id);
END;
CREATE TABLE IF NOT EXISTS review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id INTEGER NOT NULL REFERENCES reviews(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    criterion_id INTEGER REFERENCES acceptance_criteria(id) ON DELETE RESTRICT,
    result TEXT NOT NULL CHECK (result IN ('達到', '部分達到', '未達到', '無法判斷')),
    explanation TEXT,
    quote TEXT,
    suggestion TEXT,
    leader_mark TEXT CHECK (leader_mark IS NULL OR leader_mark IN ('確認', '誤判')),
    mark_reason TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_review_items_review ON review_items(review_id);
CREATE TABLE IF NOT EXISTS verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    review_item_id INTEGER REFERENCES review_items(id) ON DELETE RESTRICT,
    check_name TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('通過', '不通過', '無法核驗')),
    evidence TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_verifications_version ON verifications(version_id);

-- 正式驗收：每一筆都對應確切的任務、驗收標準與成果版本。
-- 結果分已達成、未達成、無法判定，另可附改善建議。「不適用」只能用在偏好，必要的標準不能用不適用免除
-- （要拿掉必要標準，只能修改驗收標準本身，會留下版本並觸發重新核驗）。
-- 判斷可以更正，不用為了改判斷建立新的成果版本：更正時舊的一筆標記「已被更正」並保留，新的一筆寫明理由與依據。
-- 依據可以是審核項目、程式核驗，或組長寫下的檢查說明。
CREATE TABLE IF NOT EXISTS acceptance_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    criterion_id INTEGER NOT NULL REFERENCES acceptance_criteria(id) ON DELETE RESTRICT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    result TEXT NOT NULL CHECK (result IN ('已達成', '未達成', '無法判定', '不適用')),
    suggestion TEXT,                             -- 改善建議
    review_item_id INTEGER REFERENCES review_items(id) ON DELETE RESTRICT,
    verification_id INTEGER REFERENCES verifications(id) ON DELETE RESTRICT,
    basis_note TEXT,                             -- 組長自己檢查的說明（例如「第 3 頁有結論」）
    supersedes_id INTEGER REFERENCES acceptance_results(id) ON DELETE RESTRICT,
    reason TEXT,                                 -- 更正的理由
    superseded_at TEXT,                          -- 被更正的時間（之後不再是有效判斷，但紀錄保留）
    decided_by TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    CHECK (supersedes_id IS NULL OR length(trim(coalesce(reason, ''))) > 0),
    CHECK (result <> '不適用' OR length(trim(coalesce(reason, basis_note, ''))) > 0)
);
CREATE INDEX IF NOT EXISTS ix_acceptance_results_task ON acceptance_results(task_id, version_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_acceptance_results_effective ON acceptance_results(criterion_id, version_id)
    WHERE superseded_at IS NULL;
CREATE TRIGGER IF NOT EXISTS trg_acceptance_results_match BEFORE INSERT ON acceptance_results
BEGIN
    SELECT RAISE(ABORT, '驗收標準不屬於這個任務')
    WHERE (SELECT task_id FROM acceptance_criteria WHERE id = NEW.criterion_id) IS NOT NEW.task_id;
    SELECT RAISE(ABORT, '這個成果版本沒有對應到這個任務')
    WHERE NOT EXISTS (SELECT 1 FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id = v.deliverable_id
                      WHERE v.id = NEW.version_id AND dt.task_id = NEW.task_id);
    SELECT RAISE(ABORT, '這項驗收標準指定由另一份成果驗收')
    WHERE (SELECT deliverable_id FROM acceptance_criteria WHERE id = NEW.criterion_id) IS NOT NULL
      AND (SELECT deliverable_id FROM acceptance_criteria WHERE id = NEW.criterion_id)
          IS NOT (SELECT deliverable_id FROM deliverable_versions WHERE id = NEW.version_id);
    SELECT RAISE(ABORT, '必要的驗收標準不能用「不適用」免除，要調整請修改驗收標準')
    WHERE NEW.result = '不適用' AND (SELECT strength FROM acceptance_criteria WHERE id = NEW.criterion_id) <> '偏好';
    SELECT RAISE(ABORT, '依據的審核項目不是這個版本、這項標準的審核')
    WHERE NEW.review_item_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM review_items i JOIN reviews rv ON rv.id = i.review_id
        WHERE i.id = NEW.review_item_id AND rv.version_id = NEW.version_id AND i.task_id = NEW.task_id
          AND (i.criterion_id IS NULL OR i.criterion_id = NEW.criterion_id));
    SELECT RAISE(ABORT, '依據的核驗不是這個版本的核驗')
    WHERE NEW.verification_id IS NOT NULL
      AND (SELECT version_id FROM verifications WHERE id = NEW.verification_id) IS NOT NEW.version_id;
    SELECT RAISE(ABORT, '更正的對象不是同一項標準、同一個版本的有效判斷')
    WHERE NEW.supersedes_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM acceptance_results o WHERE o.id = NEW.supersedes_id AND o.criterion_id = NEW.criterion_id
          AND o.version_id = NEW.version_id AND o.superseded_at IS NOT NULL);
END;
CREATE TRIGGER IF NOT EXISTS trg_acceptance_results_frozen BEFORE UPDATE ON acceptance_results
WHEN NOT (OLD.superseded_at IS NULL AND NEW.superseded_at IS NOT NULL
          AND OLD.result IS NEW.result AND OLD.criterion_id IS NEW.criterion_id AND OLD.version_id IS NEW.version_id
          AND OLD.review_item_id IS NEW.review_item_id AND OLD.verification_id IS NEW.verification_id
          AND OLD.basis_note IS NEW.basis_note AND OLD.decided_by IS NEW.decided_by AND OLD.decided_at IS NEW.decided_at)
BEGIN
    SELECT RAISE(ABORT, '驗收紀錄不能修改，要改判斷請用更正（會保留原本的紀錄）');
END;

-- 正式完成：一次驗收可以包含多份成果（例如 Word、PPT、程式碼），每份指定一個版本。
-- 建立方式：先新增一筆「確認中」（confirmed_at 空白），加入各成果版本，最後填上 confirmed_at，
-- 這一步由觸發器檢查所有條件，全部符合才會成功（程式檢查一次，資料庫再擋一次）。
-- 之後成果出新版本、任務內容或驗收標準有實質變更、任務多對應一份成果時，自動標記「需要重新核驗」，
-- 正式進度不再計入，要重新驗收並確認，不會直接沿用舊的確認結果。
CREATE TABLE IF NOT EXISTS task_completions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    confirmed_by TEXT NOT NULL,
    confirmed_at TEXT,
    based_on_id INTEGER REFERENCES task_completions(id) ON DELETE RESTRICT,   -- 重新核驗時，前一次的完成紀錄
    stale_at TEXT,
    stale_reason TEXT,
    revoked_at TEXT,
    revoke_reason TEXT,
    created_at TEXT NOT NULL,
    CHECK (revoked_at IS NULL OR length(trim(coalesce(revoke_reason, ''))) > 0),
    CHECK (stale_at IS NULL OR length(trim(coalesce(stale_reason, ''))) > 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_task_completions_active ON task_completions(task_id)
    WHERE revoked_at IS NULL AND confirmed_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS completion_versions (
    completion_id INTEGER NOT NULL REFERENCES task_completions(id) ON DELETE RESTRICT,
    version_id INTEGER NOT NULL REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    PRIMARY KEY (completion_id, version_id)
);
CREATE INDEX IF NOT EXISTS ix_completion_versions_version ON completion_versions(version_id);
CREATE TRIGGER IF NOT EXISTS trg_completion_versions_check BEFORE INSERT ON completion_versions
BEGIN
    SELECT RAISE(ABORT, '已經確認的正式完成不能再加入成果版本')
    WHERE (SELECT confirmed_at FROM task_completions WHERE id = NEW.completion_id) IS NOT NULL;
    SELECT RAISE(ABORT, '這個成果版本沒有對應到這個任務')
    WHERE NOT EXISTS (SELECT 1 FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id = v.deliverable_id
                      WHERE v.id = NEW.version_id
                        AND dt.task_id = (SELECT task_id FROM task_completions WHERE id = NEW.completion_id));
    SELECT RAISE(ABORT, '這份成果已經取消，不能用來驗收')
    WHERE (SELECT d.status FROM deliverable_versions v JOIN deliverables d ON d.id = v.deliverable_id WHERE v.id = NEW.version_id) = '已取消';
    SELECT RAISE(ABORT, '同一份成果在一次驗收裡只能指定一個版本')
    WHERE EXISTS (SELECT 1 FROM completion_versions cv JOIN deliverable_versions v ON v.id = cv.version_id
                  WHERE cv.completion_id = NEW.completion_id
                    AND v.deliverable_id = (SELECT deliverable_id FROM deliverable_versions WHERE id = NEW.version_id));
END;
CREATE TRIGGER IF NOT EXISTS trg_task_completions_insert BEFORE INSERT ON task_completions
BEGIN
    SELECT RAISE(ABORT, '正式完成要先加入成果版本再確認') WHERE NEW.confirmed_at IS NOT NULL;
    SELECT RAISE(ABORT, '這個任務已經移除') WHERE (SELECT removed_at FROM tasks WHERE id = NEW.task_id) IS NOT NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_task_completions_finalize BEFORE UPDATE OF confirmed_at ON task_completions
WHEN OLD.confirmed_at IS NULL AND NEW.confirmed_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, '正式完成至少要包含一個成果版本')
    WHERE NOT EXISTS (SELECT 1 FROM completion_versions WHERE completion_id = NEW.id);
    SELECT RAISE(ABORT, '這個任務還沒有驗收標準，不能標記正式完成')
    WHERE NOT EXISTS (SELECT 1 FROM acceptance_criteria WHERE task_id = NEW.task_id AND removed_at IS NULL);
    SELECT RAISE(ABORT, '任務對應的每一份成果都要指定一個版本')
    WHERE EXISTS (SELECT 1 FROM deliverable_tasks dt JOIN deliverables d ON d.id = dt.deliverable_id
                  WHERE dt.task_id = NEW.task_id AND d.status <> '已取消'
                    AND NOT EXISTS (SELECT 1 FROM completion_versions cv JOIN deliverable_versions v ON v.id = cv.version_id
                                    WHERE cv.completion_id = NEW.id AND v.deliverable_id = d.id));
    SELECT RAISE(ABORT, '每一個成果版本都要有完成的審核')
    WHERE EXISTS (SELECT 1 FROM completion_versions cv WHERE cv.completion_id = NEW.id
                    AND NOT EXISTS (SELECT 1 FROM reviews rv WHERE rv.version_id = cv.version_id AND rv.status = '完成'));
    SELECT RAISE(ABORT, '每一個成果版本都要通過成果完整性核驗')
    WHERE EXISTS (SELECT 1 FROM completion_versions cv WHERE cv.completion_id = NEW.id
                    AND NOT EXISTS (SELECT 1 FROM verifications vf WHERE vf.version_id = cv.version_id
                                    AND vf.check_name = '成果完整性' AND vf.result = '通過'));
    SELECT RAISE(ABORT, '還有必要的驗收標準沒有在這次的成果版本達成，或缺少獨立核驗的依據')
    WHERE EXISTS (
        SELECT 1 FROM acceptance_criteria c
        WHERE c.task_id = NEW.task_id AND c.removed_at IS NULL AND c.strength IN ('硬性', '待確認')
          AND (NOT EXISTS (
                 SELECT 1 FROM acceptance_results r JOIN completion_versions cv ON cv.version_id = r.version_id
                 WHERE cv.completion_id = NEW.id AND r.criterion_id = c.id AND r.superseded_at IS NULL AND r.result = '已達成'
                   AND ((r.verification_id IS NOT NULL
                         AND (SELECT result FROM verifications WHERE id = r.verification_id) = '通過')
                        OR (r.review_item_id IS NOT NULL
                            AND EXISTS (SELECT 1 FROM verifications vf WHERE vf.review_item_id = r.review_item_id
                                        AND vf.result = '通過'))
                        OR (r.decided_by = '組長' AND length(trim(coalesce(r.basis_note, ''))) > 0)))
               OR EXISTS (
                 SELECT 1 FROM acceptance_results r JOIN completion_versions cv ON cv.version_id = r.version_id
                 WHERE cv.completion_id = NEW.id AND r.criterion_id = c.id AND r.superseded_at IS NULL
                   AND r.result IN ('未達成', '無法判定'))));
END;
CREATE TRIGGER IF NOT EXISTS trg_task_completions_frozen
BEFORE UPDATE OF task_id, confirmed_by, confirmed_at, based_on_id ON task_completions
WHEN OLD.confirmed_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, '正式完成紀錄不能修改，只能撤銷或標記需要重新核驗');
END;

-- 會影響驗收結果的變更：自動標記「需要重新核驗」（只標記，不刪除，原本的紀錄保留）
CREATE TRIGGER IF NOT EXISTS trg_stale_new_version AFTER INSERT ON deliverable_versions
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'),
        stale_reason = '成果有新版本（第 ' || NEW.version_no || ' 版）'
    WHERE revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL
      AND id IN (SELECT cv.completion_id FROM completion_versions cv JOIN deliverable_versions v ON v.id = cv.version_id
                 WHERE v.deliverable_id = NEW.deliverable_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_result_corrected AFTER UPDATE OF superseded_at ON acceptance_results
WHEN OLD.superseded_at IS NULL AND NEW.superseded_at IS NOT NULL
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '驗收判斷已更正'
    WHERE task_id = NEW.task_id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL
      AND id IN (SELECT completion_id FROM completion_versions WHERE version_id = NEW.version_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_new_deliverable AFTER INSERT ON deliverable_tasks
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '任務多對應了一份成果'
    WHERE task_id = NEW.task_id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_deliverable_status AFTER UPDATE OF status ON deliverables
WHEN OLD.status IS NOT NEW.status
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '成果的狀態改變'
    WHERE revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL
      AND task_id IN (SELECT task_id FROM deliverable_tasks WHERE deliverable_id = NEW.id);
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_new_criterion AFTER INSERT ON acceptance_criteria
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '新增了驗收標準'
    WHERE task_id = NEW.task_id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_criterion_change AFTER UPDATE OF content, strength, removed_at, deliverable_id ON acceptance_criteria
WHEN OLD.content IS NOT NEW.content OR OLD.strength IS NOT NEW.strength OR OLD.removed_at IS NOT NEW.removed_at
     OR OLD.deliverable_id IS NOT NEW.deliverable_id
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '驗收標準有變更'
    WHERE task_id = NEW.task_id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_task_change AFTER UPDATE OF name, description, criteria, deliverable, task_type, removed_at ON tasks
WHEN OLD.name IS NOT NEW.name OR OLD.description IS NOT NEW.description OR OLD.criteria IS NOT NEW.criteria
     OR OLD.deliverable IS NOT NEW.deliverable OR OLD.task_type IS NOT NEW.task_type OR OLD.removed_at IS NOT NEW.removed_at
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '任務內容有實質變更'
    WHERE task_id = NEW.id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_goal_link_add AFTER INSERT ON task_goal_links
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '任務對應的目標有變更'
    WHERE task_id = NEW.task_id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_goal_link_del AFTER DELETE ON task_goal_links
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '任務對應的目標有變更'
    WHERE task_id = OLD.task_id AND revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS trg_stale_goal_change AFTER UPDATE OF item, criteria, removed_at ON goals
WHEN OLD.item IS NOT NEW.item OR OLD.criteria IS NOT NEW.criteria OR OLD.removed_at IS NOT NEW.removed_at
BEGIN
    UPDATE task_completions SET stale_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), stale_reason = '對應的目標內容有變更'
    WHERE revoked_at IS NULL AND confirmed_at IS NOT NULL AND stale_at IS NULL
      AND task_id IN (SELECT task_id FROM task_goal_links WHERE goal_id = NEW.id);
END;

-- 進度基準：每個任務的權重。版本化，同一階段只能有一個「已確認」
CREATE TABLE IF NOT EXISTS progress_baselines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    stage_id INTEGER NOT NULL REFERENCES stages(id) ON DELETE RESTRICT,
    version_no INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT '草稿' CHECK (status IN ('草稿', '已確認', '已取代', '已放棄')),
    proposed_by TEXT NOT NULL,
    reason TEXT,
    verify_report TEXT,                          -- 提出時的核驗結果（JSON）
    rev INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    confirmed_by TEXT,
    confirmed_at TEXT,
    superseded_at TEXT,
    UNIQUE (stage_id, version_no),
    CHECK (status <> '已確認' OR (confirmed_by IS NOT NULL AND confirmed_at IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_progress_baselines_confirmed ON progress_baselines(stage_id) WHERE status = '已確認';
CREATE TABLE IF NOT EXISTS baseline_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    baseline_id INTEGER NOT NULL REFERENCES progress_baselines(id) ON DELETE RESTRICT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    weight REAL NOT NULL CHECK (weight > 0),
    rationale TEXT NOT NULL CHECK (length(trim(rationale)) > 0),
    legacy_workload INTEGER,                     -- 舊版的輕中重（1 到 3），只當參考
    UNIQUE (baseline_id, task_id)
);
CREATE TRIGGER IF NOT EXISTS trg_baseline_items_insert BEFORE INSERT ON baseline_items
BEGIN
    SELECT RAISE(ABORT, '只有草稿狀態的進度基準可以修改權重')
    WHERE (SELECT status FROM progress_baselines WHERE id = NEW.baseline_id) <> '草稿';
    SELECT RAISE(ABORT, '任務不屬於這個進度基準的階段')
    WHERE NOT EXISTS (SELECT 1 FROM tasks t JOIN stages s ON s.project_id = t.project_id AND s.stage = t.stage
                      JOIN progress_baselines b ON b.stage_id = s.id WHERE b.id = NEW.baseline_id AND t.id = NEW.task_id);
    SELECT RAISE(ABORT, '同一個進度基準不能同時列入上層任務和它的子任務')
    WHERE EXISTS (SELECT 1 FROM baseline_items i JOIN tasks t ON t.id = i.task_id WHERE i.baseline_id = NEW.baseline_id
                  AND (t.parent_task_id = NEW.task_id
                       OR t.id = (SELECT parent_task_id FROM tasks WHERE id = NEW.task_id)));
END;
CREATE TRIGGER IF NOT EXISTS trg_baseline_items_update BEFORE UPDATE ON baseline_items
BEGIN
    SELECT RAISE(ABORT, '只有草稿狀態的進度基準可以修改權重')
    WHERE (SELECT status FROM progress_baselines WHERE id = OLD.baseline_id) <> '草稿';
END;
CREATE TRIGGER IF NOT EXISTS trg_baseline_items_delete BEFORE DELETE ON baseline_items
BEGIN
    SELECT RAISE(ABORT, '只有草稿狀態的進度基準可以修改權重')
    WHERE (SELECT status FROM progress_baselines WHERE id = OLD.baseline_id) <> '草稿';
END;
CREATE TRIGGER IF NOT EXISTS trg_progress_baselines_confirm BEFORE UPDATE OF status ON progress_baselines
WHEN NEW.status = '已確認'
BEGIN
    SELECT RAISE(ABORT, '只有草稿可以確認') WHERE OLD.status <> '草稿';
    SELECT RAISE(ABORT, '進度基準沒有任何任務，不能確認')
    WHERE NOT EXISTS (SELECT 1 FROM baseline_items WHERE baseline_id = NEW.id);
END;
"""

# ---------- 批次 C ----------
C_TABLES = """
-- 任務的負責人：可以多人共同負責，不強制指定主負責人
CREATE TABLE IF NOT EXISTS task_assignees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE RESTRICT,
    member_id INTEGER NOT NULL REFERENCES members(id) ON DELETE RESTRICT,
    responsibility TEXT,                         -- 這個人在這個任務負責的內容
    assigned_at TEXT NOT NULL,
    removed_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_task_assignees_active ON task_assignees(task_id, member_id) WHERE removed_at IS NULL;
CREATE INDEX IF NOT EXISTS ix_task_assignees_member ON task_assignees(member_id);
CREATE TRIGGER IF NOT EXISTS trg_task_assignees_same_project BEFORE INSERT ON task_assignees
BEGIN
    SELECT RAISE(ABORT, '負責人不是這個專題的成員')
    WHERE (SELECT project_id FROM members WHERE id = NEW.member_id) IS NOT (SELECT project_id FROM tasks WHERE id = NEW.task_id);
END;

-- 授權：預設全部拒絕，有一筆有效授權才允許（例如送內容給外部模型、讀取共編文件、發送 LINE 通知）
CREATE TABLE IF NOT EXISTS permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    resource TEXT NOT NULL DEFAULT '*',
    granted_by TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    revoked_by TEXT,
    note TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_permissions_active ON permissions(scope, resource) WHERE revoked_at IS NULL;

-- 工作佇列：Agent 的每件工作，可以追蹤狀態、重試、避免重複執行
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '待執行' CHECK (status IN ('待執行', '執行中', '等待確認', '完成', '失敗', '已取消')),
    idempotency_key TEXT UNIQUE,                 -- 同一件事重複送出時，用同一個鍵找回原本的工作，不重做
    parent_job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    depth INTEGER NOT NULL DEFAULT 0 CHECK (depth BETWEEN 0 AND 3),  -- 子工作最多三層，避免 Agent 無限展開
    payload TEXT,
    result TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    rev INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, id);
CREATE TRIGGER IF NOT EXISTS trg_jobs_transition BEFORE UPDATE OF status ON jobs
WHEN OLD.status IS NOT NEW.status
BEGIN
    SELECT RAISE(ABORT, '工作狀態不能這樣轉換')
    WHERE NOT ((OLD.status = '待執行' AND NEW.status IN ('執行中', '已取消'))
            OR (OLD.status = '執行中' AND NEW.status IN ('等待確認', '完成', '失敗', '待執行'))
            OR (OLD.status = '等待確認' AND NEW.status IN ('執行中', '完成', '失敗', '已取消'))
            OR (OLD.status = '失敗' AND NEW.status = '待執行' AND OLD.attempts < OLD.max_attempts));
END;
CREATE TABLE IF NOT EXISTS job_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
    seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('執行中', '完成', '失敗', '略過')),
    detail TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (job_id, seq)
);

-- Agent 事件：待處理與通知。需要使用者決定的事放在這裡，不會自行代替使用者決定
CREATE TABLE IF NOT EXISTS agent_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    task_id INTEGER REFERENCES tasks(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT,
    needs_action INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '待處理' CHECK (status IN ('待處理', '已處理', '已忽略', '資訊')),
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_agent_events_status ON agent_events(status, id);

-- 確認請求：Agent 要做會影響正式資料或對外的動作前，留下一筆等使用者核准或拒絕
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    event_id INTEGER REFERENCES agent_events(id) ON DELETE RESTRICT,
    action TEXT NOT NULL,
    summary TEXT,
    status TEXT NOT NULL DEFAULT '待確認' CHECK (status IN ('待確認', '核准', '拒絕', '已過期')),
    requested_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    reason TEXT,
    CHECK (status = '待確認' OR (decided_by IS NOT NULL AND decided_at IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS trg_approvals_frozen BEFORE UPDATE ON approvals
WHEN OLD.status <> '待確認'
BEGIN
    SELECT RAISE(ABORT, '確認請求已經決定，不能再改');
END;

-- 模型呼叫紀錄：每一次呼叫（包含模擬）都記錄用途、是否為模擬、是否已去識別、字數與結果
CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    purpose TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    mock INTEGER NOT NULL CHECK (mock IN (0, 1)),
    redacted INTEGER NOT NULL CHECK (redacted IN (0, 1)),
    input_chars INTEGER NOT NULL DEFAULT 0,
    output_chars INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('成功', '失敗', '被拒絕')),
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_model_calls_job ON model_calls(job_id);

-- 工作紀錄：Agent 依授權的資料自動整理，每一筆都標示真實來源、時間與可信程度
CREATE TABLE IF NOT EXISTS work_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
    task_id INTEGER REFERENCES tasks(id) ON DELETE RESTRICT,
    member_id INTEGER REFERENCES members(id) ON DELETE RESTRICT,
    summary TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('進展', '成果', '問題', 'Agent協助')),
    source_type TEXT NOT NULL CHECK (source_type IN ('與你的對話', '共編文件', 'GitHub', '成果版本', '外部AI匯入',
                                                     '組內討論紀錄', '學習平台', 'Agent執行紀錄')),
    source_label TEXT,                           -- 實際來源，例如群組名稱、文件名稱
    source_ref TEXT,                             -- 可以追溯的原始依據，例如成果版本、工作編號、提交編號
    source_time TEXT NOT NULL,                   -- 資訊本身的時間（不是整理的時間）
    evidence TEXT NOT NULL CHECK (evidence IN ('已核驗', '原始紀錄', '轉述', '推測')),  -- 轉述與推測不能當成已驗證的事實
    version_id INTEGER REFERENCES deliverable_versions(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_work_records_task ON work_records(task_id, member_id, source_time);
CREATE TRIGGER IF NOT EXISTS trg_work_records_authorized BEFORE INSERT ON work_records
WHEN NEW.source_type IN ('共編文件', 'GitHub', '外部AI匯入', '組內討論紀錄', '學習平台')
BEGIN
    SELECT RAISE(ABORT, '這個資料來源沒有授權，不能整理成工作紀錄')
    WHERE NOT EXISTS (SELECT 1 FROM permissions WHERE scope = 'read:' || NEW.source_type AND revoked_at IS NULL
                      AND (expires_at IS NULL OR expires_at > strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')));
END;
CREATE TRIGGER IF NOT EXISTS trg_work_records_verified BEFORE INSERT ON work_records
WHEN NEW.evidence = '已核驗' AND NEW.version_id IS NULL AND NEW.source_type NOT IN ('成果版本', 'Agent執行紀錄', 'GitHub')
BEGIN
    SELECT RAISE(ABORT, '只有成果版本、Agent 實際執行或 GitHub 紀錄能標為已核驗，轉述的內容不能當成已驗證的事實');
END;
"""
NEW_TABLES = NEW_TABLES + C_TABLES

# 歷史紀錄只新增不刪除：同意與撤回、版本、正式驗收、正式完成、遷移紀錄。
# 之後依隱私政策要刪除或去識別個人資料時，要用經過組長確認的專門維護程序處理，不能用一般的刪除。
APPEND_ONLY = ["member_consents", "goal_versions", "task_versions", "deliverable_versions", "acceptance_results",
               "task_completions", "completion_versions", "migration_issues", "schema_migrations",
               "model_calls", "approvals", "work_records", "job_steps", "permissions"]

APPEND_ONLY_TRIGGERS = "\n".join(f"""
CREATE TRIGGER IF NOT EXISTS trg_{t}_no_delete BEFORE DELETE ON {t}
BEGIN
    SELECT RAISE(ABORT, '這是要保留的歷史紀錄，不能刪除');
END;""" for t in APPEND_ONLY)

# 寫入守門：每張表的新增、修改、刪除都要求連線登記了 teamlead_writer()，而且版本夠新。
# 新版程式每條連線都會登記（core/tx.py 的 prepare）。舊版程式、資料庫瀏覽工具沒有這個函式，
# 一寫入就失敗，不會用舊的方式改壞已升級的資料。讀取不受影響。
MIN_WRITER = 1
GUARD_MESSAGE = "這個資料庫已經升級，只能用新版程式寫入"


def guard_triggers(tables, min_writer=None):
    """min_writer：第 1 版遷移用 MIN_WRITER（1），之後的版本重建守門時傳入新的最低版本。"""
    min_writer = MIN_WRITER if min_writer is None else min_writer
    out = []
    for t in sorted(tables):
        for op, short in (("INSERT", "i"), ("UPDATE", "u"), ("DELETE", "d")):
            out.append(f"""CREATE TRIGGER IF NOT EXISTS trg_guard_{t}_{short} BEFORE {op} ON {t}
BEGIN
    SELECT RAISE(ABORT, '{GUARD_MESSAGE}') WHERE teamlead_writer() < {min_writer};
END;""")
    return "\n".join(out)
