"""驗收標準、正式驗收與正式完成。

正式完成的條件（程式檢查一次，資料庫觸發器再擋一次）：
- 任務至少有一項有效的驗收標準
- 任務對應的每一份成果（例如 Word、PPT、程式碼）都指定一個版本
- 指定由某份成果驗收的必要標準：在那份成果的指定版本「已達成」並有獨立核驗依據
- 沒有指定成果的必要標準：這次的版本裡至少一份已達成，而且沒有任何一份記為未達成或無法判定
- 偏好標準不影響正式完成，判斷結果照樣記錄
- 正式驗收結果只有已達成、未達成、無法判定（DEC-04）。改善建議是附加內容。舊資料裡的「不適用」保留原貌，不能再新增
- 由組長確認

之後成果出新版本、任務或驗收標準有實質變更，資料庫會自動標記「需要重新核驗」，正式進度不再計入，
要重新驗收並確認，不會直接沿用舊的確認結果。

審核 Agent 的判斷只是依據，不會自動變成正式驗收。
"""
import db
from core.tx import RuleViolation, transaction

STRENGTHS = ("硬性", "偏好", "待確認")
RESULTS = ("已達成", "未達成", "無法判定")
LEGACY_RESULTS = ("不適用",)  # 只出現在第 2 版以前的舊資料，畫面上照原樣顯示並標示是舊資料
RETIRED_TEXT = "「不適用」已停用，正式驗收只有已達成、未達成、無法判定。偏好標準本來就不影響正式完成，不需要免除。"


def list_criteria(task_id, include_removed=False):
    sql = "SELECT * FROM acceptance_criteria WHERE task_id=?" + ("" if include_removed else " AND removed_at IS NULL")
    return db.query(sql + " ORDER BY position, id", (task_id,))


def set_criteria(task_id, rows, conn=None):
    """依 id 更新驗收標準：有 id 的改內容或強度，沒有 id 的新增，清單裡不見的標記移除（已經被驗收引用過的也保留紀錄）。"""
    with transaction(conn=conn) as c:
        cur = {r["id"]: dict(r) for r in c.execute(
            "SELECT * FROM acceptance_criteria WHERE task_id=? AND removed_at IS NULL", (task_id,))}
        keep = set()
        for pos, r in enumerate(rows, 1):
            strength = r.get("strength") or "待確認"
            if strength not in STRENGTHS:
                raise RuleViolation(f"強度只能是：{'、'.join(STRENGTHS)}")
            content = (r.get("content") or "").strip()
            if not content:
                continue
            cid = r.get("id")
            target = r.get("deliverable_id")
            if cid in cur:
                keep.add(cid)
                old = cur[cid]
                if old["content"] != content or old["deliverable_id"] != target:
                    # 內容或驗收的成果改了就是新的標準：舊的標記移除，新增一筆，已經做過的驗收不會被套到新內容上
                    c.execute("UPDATE acceptance_criteria SET removed_at=? WHERE id=?", (db.now(), cid))
                    c.execute("INSERT INTO acceptance_criteria (task_id, deliverable_id, position, content, strength, source,"
                              " created_at) VALUES (?,?,?,?,?,'組長',?)", (task_id, target, pos, content, strength, db.now()))
                elif old["strength"] != strength or old["position"] != pos:
                    c.execute("UPDATE acceptance_criteria SET strength=?, position=? WHERE id=?", (strength, pos, cid))
            else:
                c.execute("INSERT INTO acceptance_criteria (task_id, deliverable_id, position, content, strength, source, created_at)"
                          " VALUES (?,?,?,?,?,'組長',?)", (task_id, target, pos, content, strength, db.now()))
        for cid in set(cur) - keep:
            c.execute("UPDATE acceptance_criteria SET removed_at=? WHERE id=?", (db.now(), cid))
        # 任務表上的「完成標準」文字跟著更新，舊畫面與任務包看到的內容才會一致
        text = "\n".join(r[0] for r in c.execute(
            "SELECT content FROM acceptance_criteria WHERE task_id=? AND removed_at IS NULL ORDER BY position, id", (task_id,)))
        c.execute("UPDATE tasks SET criteria=?, rev=rev+1 WHERE id=?", (text, task_id))


def _check_basis(c, version_id, review_item_id, verification_id):
    if review_item_id:
        ok = c.execute("SELECT 1 FROM review_items i JOIN reviews r ON r.id=i.review_id WHERE i.id=? AND r.version_id=?",
                       (review_item_id, version_id)).fetchone()
        if not ok:
            raise RuleViolation("依據的審核項目不是這個版本的審核。")
    if verification_id:
        ok = c.execute("SELECT 1 FROM verifications WHERE id=? AND version_id=?", (verification_id, version_id)).fetchone()
        if not ok:
            raise RuleViolation("依據的核驗不是這個版本的核驗。")


def record_result(task_id, criterion_id, version_id, result, decided_by, *, suggestion=None, review_item_id=None,
                  verification_id=None, basis_note=None, reason=None, conn=None):
    """記下一項驗收判斷。同一個標準在同一個版本只有一筆有效判斷，要改請用 correct_result。
    結果只能是已達成、未達成、無法判定。改善建議放在 suggestion，不是另一種結果。"""
    if result in LEGACY_RESULTS:
        raise RuleViolation(RETIRED_TEXT)
    if result not in RESULTS:
        raise RuleViolation(f"驗收結果只能是：{'、'.join(RESULTS)}")
    with transaction(conn=conn) as c:
        crit = c.execute("SELECT * FROM acceptance_criteria WHERE id=?", (criterion_id,)).fetchone()
        if not crit or crit["task_id"] != task_id:
            raise RuleViolation("驗收標準不屬於這個任務。")
        if crit["removed_at"]:
            raise RuleViolation("這項驗收標準已經移除。")
        if crit["deliverable_id"]:
            vd = c.execute("SELECT deliverable_id FROM deliverable_versions WHERE id=?", (version_id,)).fetchone()
            if not vd or vd[0] != crit["deliverable_id"]:
                raise RuleViolation("這項驗收標準指定由另一份成果驗收。")
        if c.execute("SELECT 1 FROM acceptance_results WHERE criterion_id=? AND version_id=? AND superseded_at IS NULL",
                     (criterion_id, version_id)).fetchone():
            raise RuleViolation("這項標準在這個版本已經有判斷了，要改請用更正。")
        _check_basis(c, version_id, review_item_id, verification_id)
        from core import datasource  # D6b：判斷當下的類別
        cls, rev, _ = datasource.resolve_class(c, datasource.project_of_task(c, task_id))
        return c.execute("INSERT INTO acceptance_results (task_id, criterion_id, version_id, result, suggestion, review_item_id,"
                         " verification_id, basis_note, reason, decided_by, decided_at, source_class, source_rev)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (task_id, criterion_id, version_id, result, suggestion, review_item_id, verification_id,
                          basis_note, reason, decided_by, db.now(), cls, rev)).lastrowid


def validate_correction(result_id, result, reason, *, review_item_id=None, verification_id=None, task_id=None, conn=None):
    """更正判斷的檢查（不寫入）。確認審核時先檢查全部更正，再取得決定權，沒有取得決定權的入口不會改到任何判斷。"""
    if not (reason or "").strip():
        raise RuleViolation("更正判斷要寫理由。")
    if result in LEGACY_RESULTS:
        raise RuleViolation(RETIRED_TEXT)
    if result not in RESULTS:
        raise RuleViolation(f"驗收結果只能是：{'、'.join(RESULTS)}")
    with transaction(conn=conn) as c:
        old = c.execute("SELECT * FROM acceptance_results WHERE id=?", (result_id,)).fetchone()
        if not old or old["superseded_at"]:
            raise RuleViolation("這筆判斷不存在或已經被更正過。")
        if task_id is not None and old["task_id"] != task_id:
            raise RuleViolation("這筆判斷不是這個任務的。")
        _check_basis(c, old["version_id"], review_item_id, verification_id)
        return dict(old)


def correct_result(result_id, result, decided_by, reason, *, suggestion=None, review_item_id=None, verification_id=None,
                   basis_note=None, conn=None):
    """更正一項判斷：舊的一筆標記為已被更正（保留），新增一筆寫明理由與依據。不需要建立新的成果版本。
    如果這個版本已經用在正式完成，資料庫會自動標記需要重新核驗。"""
    if not (reason or "").strip():
        raise RuleViolation("更正判斷要寫理由。")
    if result in LEGACY_RESULTS:
        raise RuleViolation(RETIRED_TEXT)
    if result not in RESULTS:
        raise RuleViolation(f"驗收結果只能是：{'、'.join(RESULTS)}")
    with transaction(conn=conn) as c:
        old = c.execute("SELECT * FROM acceptance_results WHERE id=?", (result_id,)).fetchone()
        if not old or old["superseded_at"]:
            raise RuleViolation("這筆判斷不存在或已經被更正過。")
        _check_basis(c, old["version_id"], review_item_id, verification_id)
        c.execute("UPDATE acceptance_results SET superseded_at=? WHERE id=?", (db.now(), result_id))
        from core import datasource
        cls, rev, _ = datasource.resolve_class(c, datasource.project_of_task(c, old["task_id"]))
        return c.execute("INSERT INTO acceptance_results (task_id, criterion_id, version_id, result, suggestion, review_item_id,"
                         " verification_id, basis_note, supersedes_id, reason, decided_by, decided_at, source_class, source_rev)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (old["task_id"], old["criterion_id"], old["version_id"], result, suggestion, review_item_id,
                          verification_id, basis_note, result_id, reason.strip(), decided_by, db.now(), cls, rev)).lastrowid


def effective_results(task_id, version_ids=None, conn=None):
    """目前有效的判斷（被更正掉的不算）。"""
    sql = "SELECT * FROM acceptance_results WHERE task_id=? AND superseded_at IS NULL"
    args = [task_id]
    if version_ids:
        vids = [version_ids] if isinstance(version_ids, int) else list(version_ids)
        sql += f" AND version_id IN ({','.join('?' * len(vids))})"
        args += vids
    if conn is not None:
        return [dict(r) for r in conn.execute(sql, args)]
    return db.query(sql, tuple(args))


def _has_evidence(c, r):
    """已達成的判斷有沒有獨立核驗的依據：通過的程式核驗、審核項目附有通過的引文核驗，或組長寫下的檢查說明。"""
    if r["verification_id"]:
        v = c.execute("SELECT result FROM verifications WHERE id=?", (r["verification_id"],)).fetchone()
        if v and v[0] == "通過":
            return True
    if r["review_item_id"] and c.execute("SELECT 1 FROM verifications WHERE review_item_id=? AND result='通過'",
                                         (r["review_item_id"],)).fetchone():
        return True
    return r["decided_by"] == "組長" and bool((r["basis_note"] or "").strip())


def _as_list(version_ids):
    return [version_ids] if isinstance(version_ids, int) else list(dict.fromkeys(version_ids))


def completion_blockers(task_id, version_ids, conn=None):
    """還不能正式完成的原因（空清單代表可以）。version_ids：這次驗收的成果版本，每份成果一個版本。"""
    vids = _as_list(version_ids)

    def run(c):
        out = []
        t = c.execute("SELECT removed_at FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            return ["找不到這個任務。"]
        if t["removed_at"]:
            out.append("這個任務已經移除。")
        if not vids:
            out.append("至少要指定一個成果版本。")
        chosen = {}  # 成果 id → 版本 id
        for vid in vids:
            v = c.execute("SELECT v.id, v.version_no, v.deliverable_id, d.name, d.status FROM deliverable_versions v"
                          " JOIN deliverables d ON d.id=v.deliverable_id WHERE v.id=?", (vid,)).fetchone()
            if not v:
                out.append(f"找不到成果版本 {vid}。")
                continue
            if not c.execute("SELECT 1 FROM deliverable_tasks WHERE deliverable_id=? AND task_id=?",
                             (v["deliverable_id"], task_id)).fetchone():
                out.append(f"「{v['name']}」沒有對應到這個任務。")
            if v["status"] == "已取消":
                out.append(f"「{v['name']}」已經取消。")
            if v["deliverable_id"] in chosen:
                out.append(f"「{v['name']}」指定了不只一個版本。")
            chosen[v["deliverable_id"]] = vid
        for d in c.execute("SELECT d.id, d.name FROM deliverable_tasks dt JOIN deliverables d ON d.id=dt.deliverable_id"
                           " WHERE dt.task_id=? AND d.status<>'已取消'", (task_id,)):
            if d["id"] not in chosen:
                out.append(f"「{d['name']}」也對應這個任務，要一起指定版本。")
        for vid in chosen.values():
            v = c.execute("SELECT v.version_no, d.name FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                          " WHERE v.id=?", (vid,)).fetchone()
            label = f"「{v['name']}」第 {v['version_no']} 版"
            if not c.execute("SELECT 1 FROM reviews WHERE version_id=? AND status='完成'", (vid,)).fetchone():
                out.append(f"{label}還沒有完成的審核。")
        crits = c.execute("SELECT * FROM acceptance_criteria WHERE task_id=? AND removed_at IS NULL ORDER BY position",
                          (task_id,)).fetchall()
        if not crits:
            out.append("這個任務還沒有驗收標準。")
        vids_ = list(chosen.values())
        for cr in crits:
            if cr["strength"] == "偏好":
                continue
            label = f"第 {cr['position']} 項標準"
            note = "（未分類的標準先當作必要）" if cr["strength"] == "待確認" else ""
            rows = [dict(r) for r in c.execute(
                f"SELECT * FROM acceptance_results WHERE criterion_id=? AND superseded_at IS NULL"
                f" AND version_id IN ({','.join('?' * len(vids_)) or 'NULL'})", (cr["id"], *vids_))]
            bad = [r for r in rows if r["result"] in ("未達成", "無法判定")]
            good = [r for r in rows if r["result"] == "已達成"]
            if bad:
                out.append(f"{label}判定為「{bad[0]['result']}」。")
            elif not good:
                out.append(f"{label}在這次的成果版本還沒有判斷{note}。")
            elif not any(_has_evidence(c, r) for r in good):
                out.append(f"{label}判定已達成，但缺少獨立核驗的依據（引文核驗、程式核驗或你的檢查說明）。")
        return out
    if conn is not None:
        return run(conn)
    with transaction() as c:
        return run(c)


def active_completion(task_id, conn=None):
    sql = ("SELECT * FROM task_completions WHERE task_id=? AND revoked_at IS NULL AND confirmed_at IS NOT NULL")
    if conn is not None:
        r = conn.execute(sql, (task_id,)).fetchone()
        return dict(r) if r else None
    rows = db.query(sql, (task_id,))
    return rows[0] if rows else None


def _integrity_checks(c, vids):
    """確認前重新核對每個版本的內容和建立時相同（檔案沒有被改過、沒有不見），結果記成一筆程式核驗。"""
    from core import deliverables
    problems = []
    for vid in vids:
        ok, why = deliverables.check_integrity(vid, conn=c)
        c.execute("INSERT INTO verifications (version_id, check_name, result, evidence, created_at) VALUES (?,?,?,?,?)",
                  (vid, "成果完整性", "通過" if ok else "不通過", why or "雜湊值與建立時相同", db.now()))
        if not ok:
            problems.append(f"成果版本 {vid}：{why}")
    return problems


def confirm_completion(task_id, version_ids, confirmed_by="組長", conn=None):
    """組長確認正式完成。檢查與寫入在同一個交易裡，中間不會有人改掉驗收結果。
    已經有完成紀錄（包含被標記需要重新核驗的）時，舊紀錄撤銷並註明原因，新紀錄記下它是根據哪一筆重新確認。
    conn：呼叫端的交易（D4 下半：審核確認的更正、完成、結果紀錄一起寫入）。這時完整性核驗沒過會整批取消。"""
    vids = _as_list(version_ids)
    if conn is None:
        with transaction() as c:  # 先核對完整性並留下紀錄（不論通過與否都保留）
            problems = _integrity_checks(c, vids) if vids else []
    else:
        problems = _integrity_checks(conn, vids) if vids else []
    if problems:
        raise RuleViolation("成果完整性核驗沒有通過：" + "、".join(problems))
    with transaction(conn=conn) as c:
        blockers = completion_blockers(task_id, vids, conn=c)
        if blockers:
            raise RuleViolation("還不能標記正式完成：" + "".join(blockers))
        active = active_completion(task_id, conn=c)
        if active and not active["stale_at"]:
            same = {r[0] for r in c.execute("SELECT version_id FROM completion_versions WHERE completion_id=?", (active["id"],))}
            if same == set(vids):
                return active["id"]
        if active:
            reason = f"重新核驗（{active['stale_reason']}）" if active["stale_at"] else "改以新的成果版本驗收"
            c.execute("UPDATE task_completions SET revoked_at=?, revoke_reason=? WHERE id=?", (db.now(), reason, active["id"]))
        from core import datasource, evaluation  # 完成當下的執行模式與類別（D6b），評估時與專題目前來源比對
        cls, rev, _ = datasource.resolve_class(c, datasource.project_of_task(c, task_id))
        cid = c.execute("INSERT INTO task_completions (task_id, confirmed_by, based_on_id, created_at, data_type, source_class,"
                        " source_rev) VALUES (?,?,?,?,?,?,?)",
                        (task_id, confirmed_by, active["id"] if active else None, db.now(), evaluation.current_type(), cls,
                         rev)).lastrowid
        for vid in vids:
            c.execute("INSERT INTO completion_versions (completion_id, version_id) VALUES (?,?)", (cid, vid))
        c.execute("UPDATE task_completions SET confirmed_at=? WHERE id=?", (db.now(), cid))  # 資料庫在這一步再檢查一次
        t = c.execute("SELECT project_id, stage, code FROM tasks WHERE id=?", (task_id,)).fetchone()
        c.execute("INSERT INTO logs (project_id, stage, ts, actor, action, basis, result) VALUES (?,?,?,?,?,?,?)",
                  (t["project_id"], t["stage"], db.now(), confirmed_by, "確認任務正式完成",
                   "成果版本 " + "、".join(str(v) for v in vids), t["code"] or str(task_id)))
        return cid


def revoke_completion(task_id, reason, by="組長"):
    if not (reason or "").strip():
        raise RuleViolation("撤銷正式完成要寫理由。")
    with transaction() as c:
        cur = c.execute("UPDATE task_completions SET revoked_at=?, revoke_reason=? WHERE task_id=? AND revoked_at IS NULL"
                        " AND confirmed_at IS NOT NULL", (db.now(), reason.strip(), task_id))
        if cur.rowcount != 1:
            raise RuleViolation("這個任務目前沒有正式完成紀錄。")
        t = c.execute("SELECT project_id, stage, code FROM tasks WHERE id=?", (task_id,)).fetchone()
        c.execute("INSERT INTO logs (project_id, stage, ts, actor, action, basis, result) VALUES (?,?,?,?,?,?,?)",
                  (t["project_id"], t["stage"], db.now(), by, "撤銷任務正式完成", reason.strip(), t["code"] or str(task_id)))
