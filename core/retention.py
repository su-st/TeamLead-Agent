"""學期結束的去識別與刪除（D4 下半，M9-5，期中承諾）。

兩種處理，都要先預覽，再經過統一確認（project.retention，不可逆）：
- 去識別：這個專題所有資料表裡的組員姓名（含常見的簡稱）換成「組員A」「組員B」…，組員的同意紀錄保留但姓名移除。
  附件、成果檔案、匯出檔的內容無法可靠地去識別，一律刪除（紀錄與雜湊值保留）。其他存放路徑裡有姓名的檔案改名
  課程要求的檢索索引整份刪除（之後檢索時重建）。對話原文、審核紀錄等平常不能修改的紀錄，只在這個維護程序裡、
  同一個交易中暫時解除保護、處理完立刻恢復。處理後再掃描一次，還找得到姓名就整批取消，不留一半
- 刪除附件與檔案：刪除這個專題的附件檔、成果版本的檔案、匯出檔（紀錄與雜湊值保留，之後核對會顯示檔案已刪除）

不自動刪除備份：備份可能含有這個專題的資料，預覽與結果都會列出備份檔，由組長自己決定要不要處理（不擅自刪除重要備份）。
組長本人的姓名預設不處理（include_leader=True 時一起處理）。檔名欄位會一起去識別，存放路徑不改（避免找不到檔案）。
"""
import json
import re
import secrets

import db
from core import confirmations, events, paths
from core.tx import RuleViolation, StaleWrite, transaction

MODES = ("去識別", "刪除附件與檔案")
RUN_LEASE = 600
SKIP_COLS = {"sha256", "sha", "uid", "dedup_key", "idempotency_key", "status", "stage", "checksum"}
PATH_COLS = {"rel_path", "path"}  # 存放路徑：路徑裡有姓名時，檔案改名（或刪除）並更新紀錄，兩邊一致
_P = "(SELECT id FROM tasks WHERE project_id=:p)"
_V = "(SELECT v.id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id WHERE d.project_id=:p)"
_RI = f"(SELECT i.id FROM review_items i JOIN reviews r ON r.id=i.review_id WHERE r.version_id IN {_V})"
CHILD = {
    "messages": "conversation_id IN (SELECT id FROM conversations WHERE project_id=:p)",
    "message_attachments": None,
    "deliverable_versions": "deliverable_id IN (SELECT id FROM deliverables WHERE project_id=:p)",
    "version_sections": f"version_id IN {_V}", "verifications": f"version_id IN {_V}", "reviews": f"version_id IN {_V}",
    "style_suggestions": f"version_id IN {_V}", "missed_issues": f"version_id IN {_V}",
    "review_items": f"id IN {_RI}", "review_marks": f"review_item_id IN {_RI}",
    "acceptance_results": f"task_id IN {_P}", "acceptance_criteria": f"task_id IN {_P}", "task_returns": f"task_id IN {_P}",
    "task_versions": f"task_id IN {_P}", "task_assignees": f"task_id IN {_P}", "task_completions": f"task_id IN {_P}",
    "goal_versions": "goal_id IN (SELECT id FROM goals WHERE project_id=:p)",
    "member_consents": "member_id IN (SELECT id FROM members WHERE project_id=:p)",
    "job_steps": "job_id IN (SELECT id FROM jobs WHERE project_id=:p)", "approvals": "job_id IN (SELECT id FROM jobs WHERE project_id=:p)",
    "notifications": "event_id IN (SELECT id FROM agent_events WHERE project_id=:p)",
    "package_parts": "package_id IN (SELECT id FROM packages WHERE project_id=:p)",
    "revisions": f"from_version_id IN {_V}", "revision_items": f"revision_id IN (SELECT id FROM revisions WHERE from_version_id IN {_V})",
}
NEVER = {"schema_migrations", "migration_issues", "permissions", "projects"}


def _tables(c):
    out = {}
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        if t in NEVER:
            continue
        cols = c.execute(f"PRAGMA table_info({t})").fetchall()
        text = [x[1] for x in cols if (x[2] or "").upper().startswith("TEXT") and x[1] not in SKIP_COLS]
        if t in CHILD:
            if CHILD[t]:
                out[t] = (CHILD[t], text)
        elif any(x[1] == "project_id" for x in cols):
            out[t] = ("project_id=:p", text)
    return out


def _mapping(pid, include_leader):
    from core import gate
    members = [m for m in db.list_members(pid) if include_leader or m["role"] != "組長"]
    removed = db.query("SELECT * FROM members WHERE project_id=? AND removed_at IS NOT NULL", (pid,)) if "removed_at" in \
        {r["name"] for r in db.query("PRAGMA table_info(members)")} else []
    allm = {m["id"]: m for m in list(members) + [dict(r) for r in removed]}
    label, pairs = {}, []
    for i, mid in enumerate(sorted(allm)):
        tag = "組員" + (chr(ord("A") + i) if i < 26 else str(i + 1))
        label[mid] = tag
        for alias in sorted(set(gate._aliases(allm[mid]["name"])), key=len, reverse=True):
            if len(alias) >= 2 and not alias.startswith("組員"):
                pairs.append((alias, tag))
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    return label, pairs


def _files(pid):
    """這個專題要刪除的檔案：[(種類, 相對路徑, 附件編號)]。"""
    out = [("附件", r["rel_path"], r["id"]) for r in db.query("SELECT id, rel_path FROM uploads WHERE project_id=? AND removed_at IS NULL", (pid,))]
    out += [("成果檔", r["rel_path"], None) for r in db.query("SELECT rel_path FROM files WHERE project_id=?", (pid,))]
    out += [("匯出檔", r["rel_path"], None) for r in db.query("SELECT rel_path FROM exports WHERE project_id=? AND rel_path IS NOT NULL", (pid,))]
    return [x for x in out if _exists(x[1])]


def _exists(rel):
    try:
        return db.file_path(rel, must_exist=False).exists()
    except paths.PathError:
        return False


def _backups():
    root = db.DATA_DIR.parent / "backups"
    return sorted(str(p.name) for p in root.glob("*")) if root.exists() else []


def preview(pid, mode, include_leader=False):
    if mode not in MODES:
        raise RuleViolation(f"處理方式只能是：{'、'.join(MODES)}")
    if not db.get_project(pid):
        raise RuleViolation("找不到這個專題。")
    running = db.query("SELECT id FROM jobs WHERE project_id=? AND status IN ('待執行','執行中')", (pid,))
    out = {"mode": mode, "project_id": pid, "include_leader": include_leader, "running_jobs": [r["id"] for r in running],
           "backups": _backups(),
           "backup_note": "備份不會自動刪除。備份裡可能有這個專題的原始資料，請自己決定是否刪除或另外保存。"}
    if mode == "去識別":
        label, pairs = _mapping(pid, include_leader)
        counts = {}
        with transaction() as c:
            for t, (where, cols) in _tables(c).items():
                n = sum(1 for row in c.execute(f"SELECT {', '.join(cols) or 'NULL'} FROM {t} WHERE {where}", {"p": pid})
                        if any(isinstance(v, str) and any(a in v for a, _ in pairs) for v in row))
                if n:
                    counts[t] = n
        out.update({"members": [{"member_id": k, "label": v} for k, v in label.items()], "rows_by_table": counts,
                    "search_index": "整份刪除，下次檢索時重建"})
    fl = _files(pid)
    out["files"] = {k: sum(1 for x in fl if x[0] == k) for k in ("附件", "成果檔", "匯出檔")}
    return out


def request(pid, mode, include_leader=False, by="組長"):
    pv = preview(pid, mode, include_leader)
    if pv["running_jobs"]:
        raise RuleViolation("還有工作在執行，請等它們結束再處理。")
    with transaction() as c:
        rid = c.execute("INSERT INTO retention_runs (project_id, mode, preview, created_by, created_at) VALUES (?,?,?,?,?)",
                        (pid, mode, json.dumps(pv, ensure_ascii=False), by, db.now())).lastrowid
    impact = ([f"{t}：{n} 筆" for t, n in pv.get("rows_by_table", {}).items()] if mode == "去識別"
              else [f"{k}：{n} 個檔案" for k, n in pv["files"].items()]) + ["不可逆", "備份不會自動刪除"]
    cid = confirmations.request("project.retention", f"學期結束{mode}（專題 {pid}）", {"run_id": rid, "project_id": pid, "mode": mode,
                                "include_leader": include_leader, "preview": {k: pv.get(k) for k in ("rows_by_table", "files")}},
                                project_id=pid, source_entry="任務頁", impact=impact[:30])
    with transaction() as c:
        c.execute("UPDATE retention_runs SET confirmation_id=? WHERE id=?", (cid, rid))
    return {"run_id": rid, "confirmation_id": cid, "preview": pv}


def _check(p):
    run = db.query("SELECT db_done_at FROM retention_runs WHERE id=?", (p["run_id"],))
    if run and run[0]["db_done_at"]:
        return  # 資料庫階段已經完成（中斷後接續）：只剩依日誌處理檔案，不再比對預覽
    now = preview(p["project_id"], p["mode"], p["include_leader"])
    if now["running_jobs"]:
        raise RuleViolation("還有工作在執行，請等它們結束再處理。")
    if {k: now.get(k) for k in ("rows_by_table", "files")} != p["preview"]:
        raise StaleWrite("預覽之後資料有變動，請重新預覽。")


class _Partial(Exception):
    pass


def _deidentify_db(c, pid, include_leader):
    """資料庫部分（在呼叫端的交易裡）：換掉姓名、掃描殘留。回傳 (各表筆數, 成員對照, 路徑改名清單)。"""
    label, pairs = _mapping(pid, include_leader)
    rx = re.compile("|".join(re.escape(a) for a, _ in pairs)) if pairs else None
    sub = dict(pairs)
    changed, moves = {}, []
    tables = _tables(c)
    saved = [(n, sql) for n, sql in c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name IN ({})"
                                              " AND name NOT LIKE 'trg_guard_%'".format(",".join("?" * len(tables))), list(tables))]
    for n, _ in saved:  # 維護程序：暫時解除不能修改的保護（同一個交易內，結束前恢復）
        c.execute(f"DROP TRIGGER {n}")
    for t, (where, cols) in tables.items():
        if not cols or not rx:
            continue
        for row in c.execute(f"SELECT rowid AS _r, {', '.join(cols)} FROM {t} WHERE {where}", {"p": pid}).fetchall():
            upd = {col: rx.sub(lambda m: sub[m.group(0)], row[col]) for col in cols if isinstance(row[col], str) and rx.search(row[col])}
            for col in PATH_COLS & set(upd):
                moves.append((t, row[col], upd[col]))
            if upd:
                c.execute(f"UPDATE {t} SET {', '.join(f'{k}=?' for k in upd)} WHERE rowid=?", (*upd.values(), row["_r"]))
                changed[t] = changed.get(t, 0) + 1
    for mid, tag in label.items():
        c.execute("UPDATE members SET name=? WHERE id=?", (tag, mid))
    left, scan = [], _scan_rx(pid, include_leader, pairs)
    for t, (where, cols) in tables.items():  # 處理後再掃描一次，還有姓名就整批取消
        for row in c.execute(f"SELECT {', '.join(cols) or 'NULL'} FROM {t} WHERE {where}", {"p": pid}):
            if scan and any(isinstance(v, str) and scan.search(v) for v in row):
                left.append(t)
                break
    for _, sql in saved:
        c.execute(sql)
    if left:
        raise RuleViolation("去識別後仍找得到姓名，已經整批取消：" + "、".join(left))
    return changed, label, moves


def _scan_rx(pid, include_leader, pairs):
    """處理後掃描用的比對（和處理用的對照分開，測試時可以換掉來驗證整批取消）。"""
    return re.compile("|".join(re.escape(a) for a, _ in pairs)) if pairs else None


def _db_phase(run_id, p):
    """資料庫階段：去識別（若是）與檔案操作日誌在同一個交易寫入，這是處理的提交點。之後的檔案操作都依日誌進行，可以重試與對帳。
    檔案在日誌寫好之前完全不動，所以資料庫取消時檔案也不會被刪。"""
    pid = p["project_id"]
    with transaction() as c:
        confirmations.guard(c)  # 確認還持有執行權
        run = c.execute("SELECT db_done_at FROM retention_runs WHERE id=?", (run_id,)).fetchone()
        if run["db_done_at"]:
            return
        files = _files(pid)  # 去識別前的路徑（刪除用原本的路徑）
        changed, label, moves = (_deidentify_db(c, pid, p["include_leader"]) if p["mode"] == "去識別" else ({}, {}, []))
        gone = {rel for _, rel, _ in files}
        seq = 0
        for kind, rel, up in files:
            seq += 1
            c.execute("INSERT INTO retention_file_ops (run_id, seq, op, kind, src_rel, path_sha, upload_id) VALUES (?,?,'刪除',?,?,?,?)",
                      (run_id, seq, kind, rel, _sha(rel), up))
        for t, old, new in moves:  # 路徑裡有姓名、但不刪除的檔案（例如課程文件）：改名
            if old not in gone and old != new:
                seq += 1
                c.execute("INSERT INTO retention_file_ops (run_id, seq, op, kind, src_rel, dst_rel, path_sha) VALUES (?,?,'改名',?,?,?,?)",
                          (run_id, seq, "文件" if t == "documents" else t, old, new, _sha(old)))
        if p["mode"] == "去識別":
            seq += 1
            c.execute("INSERT INTO retention_file_ops (run_id, seq, op, kind) VALUES (?,?,'刪除索引','檢索索引')", (run_id, seq))
        c.execute("UPDATE retention_runs SET status='處理中', db_done_at=?, file_phase='待處理', result=? WHERE id=?",
                  (db.now(), json.dumps({"rows_by_table": changed, "members": label}, ensure_ascii=False), run_id))


def _sha(rel):
    import hashlib
    return hashlib.sha256((rel or "").encode("utf-8")).hexdigest()[:24]


def _resolve(rel):
    return db.file_path(rel, must_exist=False)


def _do_op(op):
    """執行一個檔案操作並核對實際結果。回傳 (成功, 說明)。已經做過（檔案已不存在、已經改名）也算成功，所以可以重試。"""
    if op["op"] == "刪除索引":
        from core import retrieval
        retrieval.drop_index()
        return (not retrieval.index_path().exists(), "索引檔仍然存在")
    src = _resolve(op["src_rel"])
    if op["op"] == "刪除":
        if src.exists():
            src.unlink()
        return (not src.exists(), "刪除後檔案仍然存在")
    dst = _resolve(op["dst_rel"])
    if dst.exists() and not src.exists():
        return True, ""
    if not src.exists():
        return False, "原檔與新檔都找不到"
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return (dst.exists() and not src.exists(), "改名後核對不符")


def _take_run(run_id):
    owner = secrets.token_hex(8)
    with transaction() as c:
        cur = c.execute("UPDATE retention_runs SET lease_owner=?, lease_until=? WHERE id=? AND (lease_until IS NULL OR lease_until < ?)",
                        (owner, confirmations._later(RUN_LEASE), run_id, db.now()))
        return owner if cur.rowcount == 1 else None


class _LostRun(Exception):
    pass


def _hold_run(c, run_id, owner):
    """在檔案操作的交易裡確認仍持有處理租約，並延長租約。被其他程序接手時丟出 _LostRun。"""
    cur = c.execute("UPDATE retention_runs SET lease_until=? WHERE id=? AND lease_owner=?", (confirmations._later(RUN_LEASE), run_id, owner))
    if cur.rowcount != 1:
        raise _LostRun()


def process(run_id):
    """依日誌處理還沒完成的檔案操作（每個檔案一筆結果）。
    每一個檔案的「核對租約、操作檔案、寫入結果」在同一個資料庫交易裡：接手處理的程序要先取得寫入權才能改租約，
    所以舊程序在租約被接手後不會再動任何檔案，也不會覆蓋結果。操作本身可以重做（已經刪掉算完成、已經改名算完成）。
    全部完成並核對沒有殘留才把處理紀錄標為完成。回傳目前狀態。"""
    owner = _take_run(run_id)
    if not owner:
        return {"run_id": run_id, "busy": True, **status(run_id)}
    try:
        with transaction() as c:
            _hold_run(c, run_id, owner)
            c.execute("UPDATE retention_runs SET file_phase='處理中' WHERE id=?", (run_id,))
        for op in db.query("SELECT id FROM retention_file_ops WHERE run_id=? AND status<>'完成' ORDER BY seq", (run_id,)):
            with transaction() as c:
                _hold_run(c, run_id, owner)
                op = c.execute("SELECT * FROM retention_file_ops WHERE id=?", (op["id"],)).fetchone()
                if op["status"] == "完成":
                    continue
                try:
                    ok, why = _do_op(op)
                except OSError as e:  # 例如 Windows 的檔案被占用（PermissionError）
                    ok, why = False, f"{type(e).__name__}：{e}"[:300]
                if ok:
                    # 完成並核對後清掉原路徑（路徑裡可能有姓名），只留雜湊值
                    c.execute("UPDATE retention_file_ops SET status='完成', attempts=attempts+1, error=NULL, done_at=?, src_rel=NULL WHERE id=?",
                              (db.now(), op["id"]))
                    if op["upload_id"]:
                        c.execute("UPDATE uploads SET text=NULL, removed_at=COALESCE(removed_at, ?) WHERE id=?", (db.now(), op["upload_id"]))
                else:
                    c.execute("UPDATE retention_file_ops SET status='失敗', attempts=attempts+1, error=? WHERE id=?", (why or "失敗", op["id"]))
        st = verify(run_id)
        with transaction() as c:
            _hold_run(c, run_id, owner)
            if st["complete"]:
                c.execute("UPDATE retention_runs SET status='完成', file_phase='完成', finished_at=? WHERE id=?", (db.now(), run_id))
            else:
                c.execute("UPDATE retention_runs SET status='處理中', file_phase='部分失敗' WHERE id=?", (run_id,))
        return {"run_id": run_id, **st}
    except _LostRun:
        return {"run_id": run_id, "lease_lost": True, **status(run_id)}
    finally:
        with transaction() as c:
            c.execute("UPDATE retention_runs SET lease_owner=NULL, lease_until=NULL WHERE id=? AND lease_owner=?", (run_id, owner))


def _data_files():
    """資料資料夾裡全部檔案的路徑雜湊（和日誌的 path_sha 同一種算法），用來找回已清掉路徑的檔案是否重新出現。"""
    out = {}
    root = db.DATA_DIR
    for f in root.rglob("*"):
        if f.is_file():
            try:
                rel = paths.to_stored(f, root)
            except paths.PathError:
                continue
            out[_sha(rel)] = rel
    return out


SCOPE_NOTE = ("核對範圍：還留著路徑的操作直接核對。完成時已清掉路徑的刪除，用路徑雜湊比對資料資料夾裡的全部檔案，"
              "可以發現在原位置重新出現的檔案。限制：檔案被移到資料資料夾以外或改了名字，無法用這個方法發現。")


def verify(run_id, _scan=None):
    """核對實際檔案（只讀）。回傳 complete、failed、residual，以及核對範圍與限制。residual 不含檔案路徑（可能有姓名）。"""
    ops = db.query("SELECT * FROM retention_file_ops WHERE run_id=? ORDER BY seq", (run_id,))
    residual, failed = [], []
    scan = _scan if _scan is not None else (_data_files() if any(o["status"] == "完成" and not o["src_rel"] for o in ops) else {})
    for op in ops:
        if op["status"] != "完成":
            failed.append({"seq": op["seq"], "kind": op["kind"], "op": op["op"], "error": op["error"], "attempts": op["attempts"]})
            continue
        try:
            if op["op"] == "刪除":
                if op["src_rel"] and _resolve(op["src_rel"]).exists():
                    residual.append({"seq": op["seq"], "kind": op["kind"], "problem": "日誌是完成，但檔案還在"})
                elif not op["src_rel"] and op["path_sha"] in scan:
                    residual.append({"seq": op["seq"], "kind": op["kind"], "problem": "已刪除的檔案在原位置重新出現", "reappeared": True})
            elif op["op"] == "改名":
                if not _resolve(op["dst_rel"]).exists():
                    residual.append({"seq": op["seq"], "kind": op["kind"], "problem": "改名後的檔案不見了"})
                elif (op["src_rel"] and _resolve(op["src_rel"]).exists()) or (not op["src_rel"] and op["path_sha"] in scan):
                    residual.append({"seq": op["seq"], "kind": op["kind"], "problem": "原檔名的檔案重新出現", "reappeared": True})
        except paths.PathError as e:
            residual.append({"seq": op["seq"], "kind": op["kind"], "problem": str(e)[:100]})
    run = db.query("SELECT db_done_at FROM retention_runs WHERE id=?", (run_id,))
    return {"complete": bool(run and run[0]["db_done_at"]) and not failed and not residual, "total": len(ops),
            "done": sum(1 for o in ops if o["status"] == "完成"), "failed": failed, "residual": residual,
            "checked_at": db.now(), "scope_note": SCOPE_NOTE}


def status(run_id):
    return verify(run_id)


def _requeue_reappeared(run_id):
    """重新出現的檔案：用掃描找到的實際位置新增刪除操作（原本完成的紀錄不改），處理紀錄回到處理中。"""
    scan = _data_files()
    ops = db.query("SELECT * FROM retention_file_ops WHERE run_id=? AND status='完成' AND src_rel IS NULL", (run_id,))
    hits = [(o, scan[o["path_sha"]]) for o in ops if o["path_sha"] in scan]
    if not hits:
        return 0
    with transaction() as c:
        seq = c.execute("SELECT MAX(seq) FROM retention_file_ops WHERE run_id=?", (run_id,)).fetchone()[0]
        for o, rel in hits:
            seq += 1
            c.execute("INSERT INTO retention_file_ops (run_id, seq, op, kind, src_rel, path_sha) VALUES (?,?,'刪除',?,?,?)",
                      (run_id, seq, o["kind"] + "（重新出現）", rel, o["path_sha"]))
        c.execute("UPDATE retention_runs SET status='處理中', file_phase='待處理', finished_at=NULL WHERE id=?", (run_id,))
    return len(hits)


def retry(run_id, by="組長"):
    """組長按重試（例如關掉占用檔案的程式之後）。處理完全部完成時，對應的確認由對帳補記為已執行。"""
    r = db.query("SELECT * FROM retention_runs WHERE id=?", (run_id,))
    if not r:
        raise RuleViolation("找不到這筆處理紀錄。")
    if not r[0]["db_done_at"]:
        raise RuleViolation("這筆處理還沒有開始（資料庫階段沒有完成），請先核准確認。")
    _requeue_reappeared(run_id)  # 已刪除後又重新出現的檔案一起處理
    out = process(run_id)
    if out.get("complete") and r[0]["confirmation_id"]:
        confirmations.recover(older_than_seconds=0)
    return out


def _exec(p, by):
    run_id = p["run_id"]
    try:
        _db_phase(run_id, p)
    except Exception as e:
        if not db.query("SELECT db_done_at FROM retention_runs WHERE id=?", (run_id,))[0]["db_done_at"]:
            with transaction() as c:
                c.execute("UPDATE retention_runs SET status='失敗', result=?, finished_at=? WHERE id=?",
                          (json.dumps({"error": str(e)[:300]}, ensure_ascii=False), db.now(), run_id))
        raise
    out = process(run_id)
    if not out.get("complete"):
        events.emit(f"學期結束處理（紀錄 {run_id}）還有 {len(out.get('failed', [])) + len(out.get('residual', []))} 個檔案沒有處理完",
                    "需要確認", project_id=p["project_id"], needs_action=True, dedup_key=f"retention-partial:{run_id}",
                    detail="資料庫的部分已經完成。檔案可能被其他程式占用，關掉後到處理紀錄按重試。全部核對完成前不會標示完成。")
        raise confirmations.Pending({"partial": True, "run_id": run_id, **{k: out.get(k) for k in ("total", "done", "failed", "residual")}})
    res = get(run_id)["result"] or {}
    res["backups_not_deleted"] = _backups()
    res["files"] = {"total": out["total"], "done": out["done"]}
    with transaction() as c:
        c.execute("UPDATE retention_runs SET result=? WHERE id=?", (json.dumps(res, ensure_ascii=False), run_id))
    db.log(p["project_id"], by, f"學期結束{p['mode']}", basis=f"處理紀錄 {run_id}", result=json.dumps(res, ensure_ascii=False)[:200])
    return {"run_id": run_id, **res}


def get(run_id):
    r = db.query("SELECT * FROM retention_runs WHERE id=?", (run_id,))
    if not r:
        return None
    r = dict(r[0])
    r["preview"] = json.loads(r["preview"])
    r["result"] = json.loads(r["result"]) if r["result"] else None
    r["files"] = verify(run_id) if r["db_done_at"] else None
    r["ops"] = [dict(o) for o in db.query("SELECT seq, op, kind, status, attempts, error, done_at FROM retention_file_ops WHERE run_id=?"
                                          " ORDER BY seq", (run_id,))]
    r.pop("lease_owner", None)
    return r


confirmations.register("project.retention", label="學期結束的去識別或刪除", check=_check, execute=_exec,
                       done=lambda p, r: db.query("SELECT status FROM retention_runs WHERE id=?", (p["run_id"],))[0]["status"] == "完成"
                       and verify(p["run_id"])["complete"],
                       idempotent=True, alternatives=["先匯出需要保留的資料", "只刪除附件與檔案，不去識別"])
