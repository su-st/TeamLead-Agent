"""Agent 修改副本與版本管理（D4）。

修改副本：
- 原件不修改。修改後是同一個成果的新版本（來源「Agent修改副本」，based_on_id 指向原版）
- Word 用真正的追蹤修訂（core/word_revise），組員可以在 Word 逐項接受或拒絕。簡報、ipynb、文字檔沿用舊版的修改方式，
  修訂明細一樣逐項記錄
- 每一處修改都記下依據（審核項目、風格建議或組長的說明）。找不到原文、跨段落、含欄位或圖片等不能安全修改的地方，
  標「沒有套用」與原因，不猜位置。全部都沒有套用時不建立新版本
- 建立後自動排重新審核（同一個任務的審核流程），修改副本不會因為是 Agent 改的就直接算完成
- 程式碼儲存格不修改（請組員自己改）

版本管理：
- 列出成果的版本鏈（誰以誰為基礎、來源、雜湊值、審核工作、修訂明細）
- 兩個版本的文字差異（同一個成果才能比）
"""
import difflib
import json
from pathlib import Path

import db
from core import deliverables, jobs
from core.tx import RuleViolation, transaction

MAX_EDITS = 50
CONTRIB = "原作者完成初稿，組長運用 Agent 協助修改"  # 中性寫法，不估算個人貢獻比例


def _version(version_id):
    rows = db.query("SELECT v.*, f.rel_path, f.original_name, d.project_id, d.name AS deliverable_name, d.status AS d_status"
                    " FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                    " LEFT JOIN files f ON f.id=v.file_id WHERE v.id=?", (version_id,))
    if not rows:
        raise RuleViolation("找不到這個成果版本。")
    return rows[0]


def _clean(edits, version_id):
    if not isinstance(edits, list) or not edits:
        raise RuleViolation("要給至少一處修改。")
    if len(edits) > MAX_EDITS:
        raise RuleViolation(f"一次最多 {MAX_EDITS} 處修改。")
    out = []
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            raise RuleViolation(f"第 {i} 處修改的格式不對。")
        way = e.get("方式") or e.get("method")
        orig = str(e.get("原文") or e.get("original") or "").strip()
        new = str(e.get("修改後") if e.get("修改後") is not None else (e.get("revised") or ""))
        if way not in ("取代", "新增"):
            raise RuleViolation(f"第 {i} 處修改的方式只能是「取代」或「新增」。")
        if not orig:
            raise RuleViolation(f"第 {i} 處修改沒有原文（要指出改哪裡，新增是寫在原文所在段落後面）。")
        if way == "新增" and not new.strip():
            raise RuleViolation(f"第 {i} 處是新增，但沒有新增的內容。")
        if len(orig) > 2000 or len(new) > 4000:
            raise RuleViolation(f"第 {i} 處修改太長，請拆小。")
        rid = e.get("review_item_id")
        sid = e.get("style_suggestion_id")
        if rid and not db.query("SELECT 1 FROM review_items i JOIN reviews r ON r.id=i.review_id WHERE i.id=? AND r.version_id=?",
                                (rid, version_id)):
            raise RuleViolation(f"第 {i} 處修改的依據（審核項目 {rid}）不是這個版本的審核。")
        if sid and not db.query("SELECT 1 FROM style_suggestions WHERE id=? AND version_id=?", (sid, version_id)):
            raise RuleViolation(f"第 {i} 處修改的依據（風格建議 {sid}）不是這個版本的。")
        basis = str(e.get("依據") or e.get("basis") or "").strip()
        if not (basis or rid or sid):
            raise RuleViolation(f"第 {i} 處修改要寫依據（審核項目、風格建議或你的說明）。")
        out.append({"方式": way, "原文": orig, "修改後": new, "依據": basis, "review_item_id": rid, "style_suggestion_id": sid,
                    "狀態": "已套用"})
    return out


def _apply(v, edits):
    """套用修改，回傳 (新內容 bytes 或文字, 方法)。每一項的 狀態／原因 會被寫回。"""
    from agents import maker_agent
    if v["rel_path"]:
        data = db.file_path(v["rel_path"]).read_bytes()
        ext = Path(v["original_name"]).suffix.lower()
        if ext == ".docx":
            from core import word_revise
            return word_revise.revise(data, edits), "Word追蹤修訂"
        fn = {".pptx": maker_agent._apply_pptx, ".ipynb": maker_agent._apply_ipynb}.get(ext, maker_agent._apply_text)
        if ext == ".pdf":
            raise RuleViolation("PDF 不能直接修改。請組員提供 Word 檔，或改用文字定稿。")
        return fn(data, edits), "文字修改"
    out = maker_agent._apply_text((v["text_content"] or "").encode("utf-8"), edits)
    return out.decode("utf-8"), "文字修改"


def revise(version_id, edits, by="組長", review_id=None, run_review=False):
    """建立修改副本。回傳 {revision_id, version_id, applied, skipped, job_ids}。"""
    v = _version(version_id)
    if v["d_status"] == "已取消":
        raise RuleViolation("這個成果已經取消。")
    if review_id is not None and not db.query("SELECT 1 FROM reviews WHERE id=? AND version_id=?", (review_id, version_id)):
        raise RuleViolation("依據的審核不是這個版本的。")
    ok, why = deliverables.check_integrity(version_id)
    if not ok:
        raise RuleViolation(f"原版本的內容和建立時不同，為了不在錯的內容上修改先停止：{why}")
    items = _clean(edits, version_id)
    content, method = _apply(v, items)
    applied = [e for e in items if e["狀態"] == "已套用"]
    if not applied:
        raise RuleViolation("沒有任何一處可以安全套用：" + "、".join(f"「{e['原文'][:20]}」{e.get('原因', '')}" for e in items[:5]))
    kw = {"data": content, "filename": v["original_name"]} if isinstance(content, bytes) else {"text": content}
    new_vid = deliverables.add_version(v["deliverable_id"], "Agent修改副本", author=v["author"], based_on_id=version_id,
                                       note=CONTRIB, uploaded_by=by, **kw)
    with transaction() as c:
        rid = c.execute("INSERT INTO revisions (from_version_id, to_version_id, method, review_id, requested_by, created_at)"
                        " VALUES (?,?,?,?,?,?)", (version_id, new_vid, method, review_id, by, db.now())).lastrowid
        for i, e in enumerate(items, 1):
            c.execute("INSERT INTO revision_items (revision_id, seq, method, original, revised, status, reason, basis,"
                      " review_item_id, style_suggestion_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (rid, i, e["方式"], e["原文"], e["修改後"], e["狀態"], e.get("原因"), e["依據"] or None,
                       e["review_item_id"], e["style_suggestion_id"]))
    job_ids = _queue_review(v, new_vid, rid, by)
    db.log(v["project_id"], by, "建立修改副本", basis=f"{v['deliverable_name']} 版本 {version_id}",
           result=f"新版本 {new_vid}（{method}），套用 {len(applied)} 處，沒有套用 {len(items) - len(applied)} 處")
    if run_review:
        from core import worker
        for j in job_ids:
            worker.run_specific(j)
    return {"revision_id": rid, "version_id": new_vid, "method": method, "applied": len(applied),
            "skipped": len(items) - len(applied), "job_ids": job_ids}


def _queue_review(v, new_vid, rid, by):
    """修改副本的重新審核：原版送審過的任務各排一件（沒有送審過就用成果關聯的任務）。"""
    from core import review_flow
    tids = [r["t"] for r in db.query("SELECT DISTINCT json_extract(payload,'$.task_id') AS t FROM jobs WHERE kind=?"
                                     " AND json_extract(payload,'$.version_id')=? ORDER BY t", (review_flow.JOB_KIND, v["id"]))]
    if not tids:
        tids = [r["task_id"] for r in db.query("SELECT task_id FROM deliverable_tasks WHERE deliverable_id=? ORDER BY task_id",
                                               (v["deliverable_id"],))]
    no = db.query("SELECT version_no FROM deliverable_versions WHERE id=?", (new_vid,))[0]["version_no"]
    out = []
    for t in tids:
        jid, _ = jobs.create(review_flow.JOB_KIND, f"重新審核「{v['deliverable_name']}」第 {no} 版（修改副本）",
                             project_id=v["project_id"], created_by=by,
                             payload={"task_id": t, "version_id": new_vid, "deliverable_id": v["deliverable_id"], "revision_id": rid},
                             idempotency_key=f"review:{new_vid}" if len(tids) == 1 else f"review:{new_vid}:{t}")
        out.append(jid)
    if out:
        with transaction() as c:
            c.execute("UPDATE revisions SET job_id=? WHERE id=? AND job_id IS NULL", (out[0], rid))
    return out


def get(revision_id):
    r = db.query("SELECT * FROM revisions WHERE id=?", (revision_id,))
    if not r:
        return None
    r = r[0]
    items = [dict(x) for x in db.query("SELECT seq, method, original, revised, status, reason, basis, review_item_id,"
                                        " style_suggestion_id FROM revision_items WHERE revision_id=? ORDER BY seq", (revision_id,))]
    tracked = None
    if r["method"] == "Word追蹤修訂":
        from core import word_revise
        path = deliverables.version_file(r["to_version_id"])
        tracked = word_revise.changes(path.read_bytes()) if path and path.exists() else None
    jids = [j["id"] for j in db.query("SELECT id FROM jobs WHERE json_extract(payload,'$.revision_id')=? ORDER BY id", (revision_id,))]
    return {"revision_id": r["id"], "from_version_id": r["from_version_id"], "to_version_id": r["to_version_id"],
            "method": r["method"], "review_id": r["review_id"], "job_ids": jids, "requested_by": r["requested_by"],
            "created_at": r["created_at"], "items": items, "tracked_changes": tracked,
            "note": "Word 檔的修改是追蹤修訂，組員可以在 Word 的「校閱」逐項接受或拒絕。原版本沒有被修改。"
            if r["method"] == "Word追蹤修訂" else "這個格式沒有追蹤修訂，修改內容見明細。原版本沒有被修改。"}


# ---------- 版本管理 ----------
def versions(deliverable_id):
    d = db.query("SELECT * FROM deliverables WHERE id=?", (deliverable_id,))
    if not d:
        return None
    out = []
    for v in db.query("SELECT v.*, f.original_name FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id"
                      " WHERE v.deliverable_id=? ORDER BY v.version_no", (deliverable_id,)):
        rev = db.query("SELECT id FROM revisions WHERE to_version_id=?", (v["id"],))
        ok, why = deliverables.check_integrity(v["id"])
        out.append({"version_id": v["id"], "version_no": v["version_no"], "source": v["source"], "file_name": v["original_name"],
                    "sha256": v["sha256"], "intact": ok, "integrity_note": why or None, "author": v["author"],
                    "uploaded_by": v["uploaded_by"], "based_on_id": v["based_on_id"], "note": v["note"],
                    "revision_id": rev[0]["id"] if rev else None, "created_at": v["created_at"],
                    "job_ids": [r["id"] for r in db.query("SELECT id FROM jobs WHERE json_extract(payload,'$.version_id')=?", (v["id"],))]})
    frozen = db.query("SELECT f.frozen_at FROM stage_freezes f JOIN stages s ON s.project_id=f.project_id AND s.stage=f.stage"
                      " WHERE s.id=?", (d[0]["stage_id"],))
    return {"deliverable_id": deliverable_id, "name": d[0]["name"], "status": d[0]["status"],
            "frozen_at": frozen[0]["frozen_at"] if frozen else None, "versions": out}


def text_of(version_id, view="accepted"):
    from core import review_flow
    return review_flow._content(version_id, view)


def revision_state(version_id):
    """Word 檔的修訂狀態：有沒有尚未定案的修訂、幾筆。其他格式回傳 None。"""
    v = _version(version_id)
    if not v["rel_path"] or Path(v["original_name"]).suffix.lower() != ".docx":
        return None
    from core import word_revise
    data = db.file_path(v["rel_path"]).read_bytes()
    pend = word_revise.changes(data) if word_revise.has_revisions(data) else []
    return {"has_pending": bool(pend), "pending_count": len(pend),
            "inserted": sum(1 for c in pend if c["type"] == "插入"), "deleted": sum(1 for c in pend if c["type"] == "刪除")}


def diff(a, b, context=2, view="accepted"):
    """兩個版本的文字差異（以段落為單位）。只能比較同一個成果的版本。
    view：Word 有尚未定案的修訂時要比較哪一種內容，accepted（全部接受後，預設）或 original（原稿，等於全部拒絕）。"""
    if view not in ("accepted", "original"):
        raise RuleViolation("view 只能是 accepted 或 original。")
    va, vb = _version(a), _version(b)
    if va["deliverable_id"] != vb["deliverable_id"]:
        raise RuleViolation("只能比較同一個成果的兩個版本。")
    ta, tb = text_of(a, view), text_of(b, view)
    la = [x for x in ta.splitlines() if x.strip()]
    lb = [x for x in tb.splitlines() if x.strip()]
    hunks = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, la, lb, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        hunks.append({"type": {"replace": "修改", "delete": "刪除", "insert": "新增"}[tag],
                      "before": la[i1:i2], "after": lb[j1:j2], "before_line": i1 + 1, "after_line": j1 + 1})
    sa, sb = revision_state(a), revision_state(b)
    note = None
    if (sa and sa["has_pending"]) or (sb and sb["has_pending"]):
        note = ("有尚未定案的追蹤修訂，這裡比較的是「" + ("全部接受後" if view == "accepted" else "原稿（全部拒絕）")
                + "」的文字。組員在 Word 逐項接受或拒絕後，實際內容可能不同。")
    return {"from_version_id": a, "to_version_id": b, "view": view, "changes": hunks, "same": not hunks,
            "from_chars": len(ta), "to_chars": len(tb), "revision_state": {"from": sa, "to": sb}, "note": note}


# ---------- 階段凍結 ----------
def freeze_preview(pid, stage):
    if not db.get_stage(pid,stage):
        raise RuleViolation("階段不正確。")
    if db.query("SELECT 1 FROM stage_freezes WHERE project_id=? AND stage=?", (pid, stage)):
        raise RuleViolation(f"{stage}已經凍結。")
    goals = db.query("SELECT id, status FROM goals WHERE project_id=? AND stage=? ORDER BY id", (pid, stage))
    tasks = db.query("SELECT id, status FROM tasks WHERE project_id=? AND stage=? ORDER BY id", (pid, stage))
    vers = db.query("SELECT v.id, v.sha256, v.deliverable_id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                    " JOIN stages s ON s.id=d.stage_id WHERE s.project_id=? AND s.stage=? ORDER BY v.id", (pid, stage))
    running = db.query("SELECT id, title FROM jobs WHERE project_id=? AND status IN ('待執行','執行中','等待確認')", (pid,))
    return {"goals": [dict(g) for g in goals], "tasks": [dict(t) for t in tasks],
            "versions": [dict(v) for v in vers], "running_jobs": [dict(j) for j in running]}


def request_freeze(pid, stage, by="組長", source_entry="任務頁"):
    """階段凍結要經過統一確認（不可逆）。回傳確認編號。"""
    from core import confirmations
    snap = freeze_preview(pid, stage)
    impact = [f"凍結後{stage}的目標 {len(snap['goals'])} 項、任務 {len(snap['tasks'])} 項、成果版本 {len(snap['versions'])} 個都不能再修改",
              "凍結不能取消", "下一個階段要延續的內容，在新階段重新建立並記錄來源"]
    if snap["running_jobs"]:
        impact.append(f"還有 {len(snap['running_jobs'])} 件工作沒有結束，建議等它們結束再凍結")
    return confirmations.request("stage.freeze", f"凍結{stage}的正式版本", {"project_id": pid, "stage": stage, "snapshot": snap},
                                 project_id=pid, source_entry=source_entry, impact=impact)


def _freeze_check(p):
    if db.query("SELECT 1 FROM stage_freezes WHERE project_id=? AND stage=?", (p["project_id"], p["stage"])):
        raise RuleViolation("這個階段已經凍結。")
    now = freeze_preview(p["project_id"], p["stage"])
    key = lambda s: ([g["id"] for g in s["goals"]], [t["id"] for t in s["tasks"]], [(v["id"], v["sha256"]) for v in s["versions"]])  # noqa: E731
    if key(now) != key(p["snapshot"]):
        from core.tx import StaleWrite
        raise StaleWrite("確認之後目標、任務或成果版本有變動，請重新產生凍結確認。")


def _freeze_exec(p, by):
    snap = freeze_preview(p["project_id"], p["stage"])
    from core import confirmations
    with transaction() as c:
        confirmations.guard(c)
        fid = c.execute("INSERT INTO stage_freezes (project_id, stage, snapshot, frozen_by, frozen_at) VALUES (?,?,?,?,?)",
                        (p["project_id"], p["stage"], json.dumps(snap, ensure_ascii=False), by, db.now())).lastrowid
    db.log(p["project_id"], by, "凍結階段", basis=p["stage"], result=f"凍結紀錄 {fid}", stage=p["stage"])
    return {"freeze_id": fid}


def frozen(pid, stage):
    r = db.query("SELECT * FROM stage_freezes WHERE project_id=? AND stage=?", (pid, stage))
    return dict(r[0]) if r else None


def _register():
    from core import confirmations
    confirmations.register("stage.freeze", label="凍結階段正式版本", check=_freeze_check, execute=_freeze_exec,
                           done=lambda p, r: bool(db.query("SELECT 1 FROM stage_freezes WHERE project_id=? AND stage=?",
                                                           (p["project_id"], p["stage"]))),
                           alternatives=["先處理還沒結束的工作", "先不凍結，繼續修改"])


_register()
