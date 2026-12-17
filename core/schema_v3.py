"""第 3 版結構（D3）：對話、統一確認。只新增，不改第 1、2 版。

- conversations：全域對話與各專題主對話。可以從任務、文件、工作進入，進入點記在訊息的 context，不另造隔離的聊天室
- messages：使用者訊息先存檔再處理。Agent 回覆的狀態：處理中 → 串流中 → 完成，或中止、失敗。
  結束後內容不能再改（中止與失敗保留已經產生的部分），要更正就新增一則
- projects 加上學期、非課程專題、釘選、最近開啟時間（列表與篩選用）
- confirmations：統一確認。同一件事從對話、任務頁、通知進入都用同一個確認編號，只能決定一次。
  討論不等於同意，只有呼叫確認才算。執行前會檢查資料是否已經變動，變動了就過期，不會用舊的內容執行
課程要求檢索的索引不放在這裡：它是可以隨時從文件重建的衍生資料，放在獨立的索引檔（core/retrieval.py），
學期結束刪除或去識別時可以整份刪掉重建。
"""

ADD_COLUMNS = [
    ("projects", "term_label", "TEXT"),             # 學期，例如「115-1」，由組長填或從課程資料辨識
    ("projects", "non_course", "INTEGER NOT NULL DEFAULT 0"),  # 不是課程的專題（例如競賽、產學）
    ("projects", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("projects", "last_accessed_at", "TEXT"),
    ("messages", "rev", "INTEGER NOT NULL DEFAULT 0"),        # 每次內容變動加一，前端斷線後用來對齊
    ("confirmations", "alternatives", "TEXT"),       # JSON：除了核准與拒絕之外可以做的事
]

NEW_TABLES = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '使用中' CHECK (status IN ('使用中', '封存')),
    summary TEXT,                   -- 較早訊息的摘要（模型產生，原文仍保留在 messages）
    summary_upto INTEGER,           -- 摘要涵蓋到哪一則訊息
    summary_call_id INTEGER REFERENCES model_calls(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversations_project ON conversations(project_id, updated_at);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN ('user', 'agent', 'system')),
    text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('處理中', '串流中', '完成', '中止', '失敗')),
    reply_to INTEGER REFERENCES messages(id) ON DELETE RESTRICT,
    context TEXT,                   -- JSON：從哪裡進入（task_id、job_id、document_id）
    sources TEXT,                   -- JSON：回覆用到的資料 [{ref, label}]
    actions TEXT,                   -- JSON：Agent 執行或提議的動作
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    model_call_id INTEGER REFERENCES model_calls(id) ON DELETE RESTRICT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (role <> 'user' OR status = '完成'),
    CHECK (status <> '失敗' OR length(trim(coalesce(error, ''))) > 0)
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_updated ON messages(updated_at);

CREATE TRIGGER IF NOT EXISTS trg_messages_final BEFORE UPDATE ON messages
WHEN OLD.status IN ('完成', '中止', '失敗')
BEGIN
    SELECT RAISE(ABORT, '已經結束的訊息不能修改，要更正請新增一則');
END;
CREATE TRIGGER IF NOT EXISTS trg_messages_status BEFORE UPDATE OF status ON messages
WHEN OLD.status IS NOT NEW.status AND NOT (
       (OLD.status = '處理中' AND NEW.status IN ('串流中', '完成', '中止', '失敗'))
    OR (OLD.status = '串流中' AND NEW.status IN ('完成', '中止', '失敗')))
BEGIN
    SELECT RAISE(ABORT, '訊息狀態不能這樣轉換');
END;
CREATE TRIGGER IF NOT EXISTS trg_messages_no_delete BEFORE DELETE ON messages
BEGIN
    SELECT RAISE(ABORT, '對話原文不能刪除（學期結束的刪除或去識別要用專門的維護程序）');
END;
CREATE TRIGGER IF NOT EXISTS trg_messages_same_conversation BEFORE INSERT ON messages
WHEN NEW.reply_to IS NOT NULL AND (SELECT conversation_id FROM messages WHERE id = NEW.reply_to) <> NEW.conversation_id
BEGIN
    SELECT RAISE(ABORT, '回覆要在同一個對話裡');
END;

CREATE TABLE IF NOT EXISTS confirmations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(16)))),
    action TEXT NOT NULL,           -- 例如 goals.confirm、tasks.confirm、topic.confirm、review.confirm
    summary TEXT NOT NULL,
    impact TEXT,                    -- JSON：會影響哪些資料
    payload TEXT NOT NULL,          -- JSON：執行需要的內容，含建立時的資料版本
    status TEXT NOT NULL DEFAULT '待確認' CHECK (status IN ('待確認', '核准', '拒絕', '已過期', '已執行', '執行失敗')),
    project_id INTEGER REFERENCES projects(id) ON DELETE RESTRICT,
    source_entry TEXT NOT NULL CHECK (source_entry IN ('對話', '任務頁', '審核', '通知', '系統')),
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE RESTRICT,
    message_id INTEGER REFERENCES messages(id) ON DELETE RESTRICT,
    job_id INTEGER REFERENCES jobs(id) ON DELETE RESTRICT,
    dedup_key TEXT UNIQUE,
    requested_at TEXT NOT NULL,
    expires_at TEXT,
    decided_at TEXT,
    decided_by TEXT,
    decided_via TEXT,
    reason TEXT,
    executed_at TEXT,
    result TEXT,
    rev INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_confirmations_status ON confirmations(status, project_id);

CREATE TRIGGER IF NOT EXISTS trg_confirmations_transition BEFORE UPDATE OF status ON confirmations
WHEN OLD.status IS NOT NEW.status AND NOT (
       (OLD.status = '待確認' AND NEW.status IN ('核准', '拒絕', '已過期'))
    OR (OLD.status = '核准' AND NEW.status IN ('已執行', '執行失敗', '已過期')))
BEGIN
    SELECT RAISE(ABORT, '確認狀態不能這樣轉換（每個確認只能決定一次）');
END;
CREATE TRIGGER IF NOT EXISTS trg_confirmations_fixed BEFORE UPDATE ON confirmations
WHEN NEW.action <> OLD.action OR NEW.payload <> OLD.payload OR NEW.summary <> OLD.summary
BEGIN
    SELECT RAISE(ABORT, '確認的內容不能修改，要改請建立新的確認');
END;
CREATE TRIGGER IF NOT EXISTS trg_confirmations_no_delete BEFORE DELETE ON confirmations
BEGIN
    SELECT RAISE(ABORT, '確認紀錄不能刪除');
END;
"""

MIN_WRITER = 3
