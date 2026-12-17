"""正式完成的有效條件（正式進度、專題總覽、目標達成度共用，不各自維護）。

有效完成：組長已確認（confirmed_at 有值）、沒有撤銷（revoked_at 空）、沒有因成果、驗收標準、任務或目標變動而需要重新核驗
（stale_at 空）。stale_at 由資料庫觸發器在相關資料變動時設定（見 schema_v1）。
"""


def valid_where(alias=""):
    a = f"{alias}." if alias else ""
    return f"{a}revoked_at IS NULL AND {a}confirmed_at IS NOT NULL AND {a}stale_at IS NULL"


def stale_where(alias=""):
    a = f"{alias}." if alias else ""
    return f"{a}revoked_at IS NULL AND {a}confirmed_at IS NOT NULL AND {a}stale_at IS NOT NULL"


def valid(conn, task_ids):
    """{task_id: {"completion_id", "data_type", "source_class"}}，只含有效完成。"""
    ids = list(task_ids)
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    return {r["task_id"]: {"completion_id": r["id"], "data_type": r["data_type"], "source_class": r["source_class"]}
            for r in conn.execute(f"SELECT id, task_id, data_type, source_class FROM task_completions WHERE task_id IN ({q})"
                                  f" AND {valid_where()}", ids)}


def source_check(conn, valid_map, stype):
    """D6b：有效完成是否可以算在專題目前的來源（stype）底下。目標達成度與任務目標達成度共用。
    完成紀錄、這次完成所用的成果版本、這些版本上目前有效的驗收判斷，三者當下記下的類別都要等於 stype。
    第 8 版以前沒有類別的記成「未記錄」，不算。stype 是未知時不比對（結果本來就標來源未知、不算真實）。
    回傳 {task_id: [不符的原因, ...]}，空串列代表可以算。"""
    out = {}
    for tid, v in valid_map.items():
        if stype == "未知":
            out[tid] = []
            continue
        reasons = []
        if v["source_class"] != stype:
            reasons.append({"what": "完成紀錄", "source": v["source_class"] or "未記錄"})
        for r in conn.execute("SELECT v.id, v.source_class FROM completion_versions cv JOIN deliverable_versions v ON v.id=cv.version_id"
                              " WHERE cv.completion_id=?", (v["completion_id"],)):
            if r["source_class"] != stype:
                reasons.append({"what": "成果版本", "id": r["id"], "source": r["source_class"] or "未記錄"})
        for r in conn.execute("SELECT a.id, a.source_class FROM acceptance_results a JOIN completion_versions cv"
                              " ON cv.version_id=a.version_id WHERE cv.completion_id=? AND a.task_id=? AND a.superseded_at IS NULL",
                              (v["completion_id"], tid)):
            if r["source_class"] != stype:
                reasons.append({"what": "驗收判斷", "id": r["id"], "source": r["source_class"] or "未記錄"})
        out[tid] = reasons
    return out


def needs_recheck(conn, task_ids):
    """{task_id: 需要重新核驗的原因}。"""
    ids = list(task_ids)
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    return {r["task_id"]: r["stale_reason"] for r in conn.execute(
        f"SELECT task_id, stale_reason FROM task_completions WHERE task_id IN ({q}) AND {stale_where()}", ids)}
