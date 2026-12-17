"""第 8 版結構（D6b）：評估資料記錄「發生當下」的來源，不再依專題目前的來源回頭分類。只新增欄位，不改第 1 到 7 版。

- evaluation_events.eval_class：事件發生當下判定的類別（真實、控制、模擬、歷史、未知），source_rev 是當時專題來源紀錄的編號，
  run_mode 是當時的執行模式。第 8 版以前的事件是空值：明示是控制、模擬、歷史的照舊，記成真實的一律當成未知（保守，不算真實）
- task_completions、acceptance_results、deliverable_versions 多記 source_class 與 source_rev（產生當下的類別）。
  達成度只有完成紀錄、驗收判斷、成果版本的當下類別都和專題目前來源相同時才算，空值（第 8 版以前）當成未記錄，不算
"""

CLASS_CHECK = "CHECK ({col} IS NULL OR {col} IN ('真實', '控制', '模擬', '歷史', '未知'))"

ADD_COLUMNS = [
    ("evaluation_events", "eval_class", "TEXT " + CLASS_CHECK.format(col="eval_class")),
    ("evaluation_events", "source_rev", "INTEGER"),
    ("evaluation_events", "run_mode", "TEXT"),
    ("task_completions", "source_class", "TEXT " + CLASS_CHECK.format(col="source_class")),
    ("task_completions", "source_rev", "INTEGER"),
    ("acceptance_results", "source_class", "TEXT " + CLASS_CHECK.format(col="source_class")),
    ("acceptance_results", "source_rev", "INTEGER"),
    ("deliverable_versions", "source_class", "TEXT " + CLASS_CHECK.format(col="source_class")),
    ("deliverable_versions", "source_rev", "INTEGER"),
]

NEW_TABLES = """
CREATE INDEX IF NOT EXISTS idx_eval_class ON evaluation_events(metric, eval_class);
"""

APPEND_ONLY_TRIGGERS = ""

MIN_WRITER = 8
