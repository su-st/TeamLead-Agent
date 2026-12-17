"""匯出（D4 下半，M2-9）：任務包、專題摘要、成果版本匯出成 Word 或 ZIP。

- 背景工作產生，不呼叫模型（只用已經存好的內容），不代為寄送或上傳，檔案只放在資料資料夾的 exports 底下
- 每次匯出記下清單（manifest）：來源（任務包版本、成果版本）、每個檔案的雜湊值，匯出檔本身的雜湊值也記下
- 任務包可以只匯出「變更」：和上一版任務包相比，個人內容有變的成員才匯出（since_rev 指定比較的版本）
- PDF 需要另外的套件，還沒有經過套件審查，所以目前不提供（之後審查通過再加）
- 下載要帶權杖（和寫入相同），GET 不會產生檔案
"""
import hashlib
import io
import json
import zipfile
from pathlib import Path

import db
from core import jobs, paths, worker
from core.tx import RuleViolation, transaction

JOB_KIND = "匯出"
SCOPES = ("任務包", "專題摘要", "成果版本")
FORMATS = ("docx", "zip")


def request(pid, scope, fmt, *, stage=None, target_ids=None, mode="全部", since_rev=None, by="組長", run=False):
    if not db.get_project(pid):
        raise RuleViolation("找不到這個專題。")
    if scope not in SCOPES:
        raise RuleViolation(f"匯出範圍只能是：{'、'.join(SCOPES)}")
    if fmt not in FORMATS:
        raise RuleViolation("匯出格式目前只有 docx 與 zip（PDF 要等套件審查）。")
    if mode not in ("全部", "變更"):
        raise RuleViolation("匯出方式只能是全部或變更。")
    target_ids = target_ids or {}
    if scope == "任務包":
        if "package_format" in target_ids and (fmt != "zip" or target_ids["package_format"] not in ("md", "docx", "both")):
            raise RuleViolation("任務包 ZIP 內的格式只能選 Markdown、Word 或兩者。")
        pk = db.query("SELECT * FROM packages WHERE id=? AND project_id=?", (target_ids.get("package_id"), pid))
        if not pk:
            raise RuleViolation("請指定這個專題的任務包版本（package_id）。")
        if mode == "變更" and not since_rev:
            raise RuleViolation("只匯出變更時要指定比較的任務包版本（since_rev）。")
    if scope == "成果版本":
        vids = target_ids.get("version_ids") or []
        if not vids:
            raise RuleViolation("請指定要匯出的成果版本（version_ids）。")
        ok = db.query(f"SELECT COUNT(*) n FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id WHERE d.project_id=?"
                      f" AND v.id IN ({','.join('?' * len(vids))})", (pid, *vids))[0]["n"]
        if ok != len(set(vids)):
            raise RuleViolation("有成果版本不屬於這個專題。")
        if fmt != "zip":
            raise RuleViolation("成果版本只能匯出成 zip（保留原始檔案）。")
    if scope == "專題摘要" and (not stage or not db.get_stage(pid,stage)):
        raise RuleViolation("專題摘要要指定階段。")
    with transaction() as c:
        eid = c.execute("INSERT INTO exports (project_id, scope, stage, target_ids, format, mode, since_rev, created_by, created_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", (pid, scope, stage, json.dumps(target_ids, ensure_ascii=False), fmt, mode,
                                                        since_rev, by, db.now())).lastrowid
        jid, _ = jobs.create(JOB_KIND, f"匯出{scope}（{fmt}）", project_id=pid, created_by=by, payload={"export_id": eid},
                             idempotency_key=f"export:{eid}", conn=c)
        c.execute("UPDATE exports SET job_id=? WHERE id=?", (jid, eid))
    if run:
        worker.run_specific(jid)
    return {"export_id": eid, "job_id": jid}


def _docx(title, sections):
    """sections：[(標題, 段落文字)]。用 Word 內建樣式，不需要範本。"""
    from docx import Document
    from docx.enum.text import WD_BREAK
    d = Document()
    d.add_heading(title, level=0)
    first = True
    for head, body in sections:
        if not first:
            d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        first = False
        for ln in body.splitlines():
            if ln.startswith("# "):
                d.add_heading(ln[2:], level=1)
            elif ln.startswith("## "):
                d.add_heading(ln[3:], level=2)
            elif ln.startswith("### "):
                d.add_heading(ln[4:], level=3)
            elif ln.startswith("- [ ] "):
                d.add_paragraph("☐ " + ln[6:], style="List Bullet")
            elif ln.startswith("- "):
                d.add_paragraph(ln[2:], style="List Bullet")
            elif ln.strip():
                d.add_paragraph(ln)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _common_markdown(pkg):
    """Read only the published common snapshot, never the current working draft."""
    common = pkg["common"]
    p = common["project"]
    lines = [f"# 共同版任務包（第 {pkg['version_no']} 版）",
             f"- 專題：{p['course']}／{p['topic'] or '題目未定'}",
             f"- 階段：{p['stage']}　截止日：{p['deadline'] or '未定'}",
             f"- 組長：{p['leader']}"]
    if p.get("ai_policy"):
        lines.append(f"- AI 使用規範：{p['ai_policy']}")
    sections = [
        ("全組目標", [f"{g['code']} {g['item']}" + (f"：{g['criteria']}" if g.get("criteria") else "")
                      + (f"（{g['status']}）" if g.get("status") else "") for g in common["goals"]]),
        ("分工", [f"{t['code']} {t['name']}　負責人：{t['assignee']}　截止日：{t['due_date'] or '未定'}"
                + (f"　階段：{t['phase']}" if t.get("phase") else "") for t in common["tasks"]]),
        ("階段安排", [f"{ph['name']}" + (f"（{ph['due']}）" if ph.get("due") else "") for ph in common["phases"]]),
        ("課程文件", [f"{d['name']}（{d['type']}）" for d in common["documents"]]),
        ("共同寫作規則", [r["content"] for r in common["rules"]]),
    ]
    for heading, entries in sections:
        lines.extend(["", "## " + heading, ""])
        lines.extend("- " + entry for entry in entries or ["無"])
    return "\n".join(lines) + "\n"


def _package_files(e, target):
    from core import packages
    pkg = packages.get(target["package_id"])
    members = [p["member_id"] for p in pkg["parts"]]
    if target.get("member_ids"):
        members = [m for m in members if m in target["member_ids"]]
    include_common = e["format"] == "zip" and not target.get("member_ids")
    skipped = []
    if e["mode"] == "變更":
        prev = db.query("SELECT id FROM packages WHERE project_id=? AND stage=? AND version_no=?", (pkg["project_id"], pkg["stage"], e["since_rev"]))
        if not prev:
            raise RuleViolation(f"找不到第 {e['since_rev']} 版任務包。")
        previous = packages.get(prev[0]["id"])
        include_common = include_common and previous["common"] != pkg["common"]
        old = {p["member_id"]: {k: v for k, v in p.items() if k != "member_id"} for p in previous["parts"]}
        now = {p["member_id"]: {k: v for k, v in p.items() if k != "member_id"} for p in pkg["parts"]}
        changed = [m for m in members if old.get(m) != now.get(m)]
        skipped = [m for m in members if m not in changed]
        members = changed
    if not members and not include_common:
        raise RuleViolation("沒有要匯出的成員（和比較的版本相比沒有變更）。")
    files = [(f"任務包_{next(p['member'] for p in pkg['parts'] if p['member_id'] == m)}.md", packages.markdown(pkg, m).encode("utf-8"))
             for m in members]
    if include_common:
        files.insert(0, ("共同版任務包.md", _common_markdown(pkg).encode("utf-8")))
    sources = {"package_id": pkg["package_id"], "package_version": pkg["version_no"], "members": members, "skipped_unchanged": skipped}
    title = f"任務包（第 {pkg['version_no']} 版）"
    return title, files, sources


def _summary_files(e):
    from core import plans
    ov = plans.overview(e["project_id"], e["stage"])
    lines = [f"# {e['stage']}專題摘要", "", "## 目標", ""] + [f"- {g['code']} {g['item']}（{g['status']}）" for g in ov["goals"]]
    lines += ["", "## 分工", ""] + [f"- {t['code']} {t['name']}：{t['assignee'] or '未指定'}，截止 {t['due_date'] or '未定'}" for t in ov["tasks"]]
    return f"{e['stage']}專題摘要", [("專題摘要.md", "\n".join(lines).encode("utf-8"))], {"stage": e["stage"],
                                                                                    "goals_base": ov["goals_base"], "tasks_base": ov["tasks_base"]}


def _version_files(target):
    from core import deliverables, revisions
    files, sources = [], []
    for vid in target["version_ids"]:
        ok, why = deliverables.check_integrity(vid)
        if not ok:
            raise RuleViolation(f"成果版本 {vid} 的內容和建立時不同，不匯出：{why}")
        path = deliverables.version_file(vid)
        v = db.query("SELECT v.version_no, v.sha256, d.name FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id WHERE v.id=?",
                     (vid,))[0]
        if path:
            data, name = path.read_bytes(), f"{v['name']}_v{v['version_no']}{Path(path).suffix}"
        else:
            data, name = revisions.text_of(vid).encode("utf-8"), f"{v['name']}_v{v['version_no']}.txt"
        files.append((name, data))
        sources.append({"version_id": vid, "sha256": v["sha256"]})
    return "成果版本", files, {"versions": sources}


def _handle(ctx):
    eid = ctx.payload["export_id"]
    e = dict(db.query("SELECT * FROM exports WHERE id=?", (eid,))[0])
    if e["status"] != "待產生":
        return {"status": "完成", "result": {"export_id": eid, "status": e["status"]}}
    target = json.loads(e["target_ids"] or "{}")
    try:
        with jobs.step(ctx.job_id, "整理匯出內容（不呼叫模型）") as s:
            if e["scope"] == "任務包":
                title, files, sources = _package_files(e, target)
            elif e["scope"] == "專題摘要":
                title, files, sources = _summary_files(e)
            else:
                title, files, sources = _version_files(target)
            s["detail"] = f"{len(files)} 個檔案"
        with jobs.step(ctx.job_id, f"產生 {e['format']} 檔") as s:
            if e["format"] == "docx":
                data = _docx(title, [(n, d.decode("utf-8")) for n, d in files])
                name = f"{title}.docx"
                manifest = {"files": [{"name": name, "sha256": _sha(data)}], "parts": [{"name": n, "sha256": _sha(d)} for n, d in files]}
            else:
                buf = io.BytesIO()
                manifest = {"files": []}
                selection = target.get("package_format", "both") if e["scope"] == "任務包" else "both"
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    for n, d in files:
                        if selection != "docx":
                            z.writestr(n, d)
                            manifest["files"].append({"name": n, "sha256": _sha(d), "size": len(d)})
                        if selection != "md" and n.endswith(".md"):
                            dn = n[:-3] + ".docx"
                            dd = _docx(n[:-3], [(n, d.decode("utf-8"))])
                            z.writestr(dn, dd)
                            manifest["files"].append({"name": dn, "sha256": _sha(dd), "size": len(dd)})
                    z.writestr("manifest.json", json.dumps({**manifest, "sources": sources}, ensure_ascii=False, indent=1))
                data, name = buf.getvalue(), f"{title}.zip"
            manifest["sources"] = sources
            folder = db.DATA_DIR / "exports" / e["uid"]
            folder.mkdir(parents=True, exist_ok=True)
            target_path = folder / Path(name).name
            rel = paths.to_stored(target_path, db.DATA_DIR)
            target_path.write_bytes(data)
            s["detail"] = f"{len(data)} bytes"
        with transaction() as c:
            c.execute("UPDATE exports SET status='完成', manifest=?, rel_path=?, sha256=?, size=?, finished_at=? WHERE id=? AND status='待產生'",
                      (json.dumps(manifest, ensure_ascii=False), rel, _sha(data), len(data), db.now(), eid))
    except RuleViolation as err:
        with transaction() as c:
            c.execute("UPDATE exports SET status='失敗', error=?, finished_at=? WHERE id=? AND status='待產生'", (str(err)[:300], db.now(), eid))
        return {"status": "失敗", "error": str(err)[:300]}
    return {"status": "完成", "result": {"export_id": eid}}


def get(export_id):
    r = db.query("SELECT * FROM exports WHERE id=?", (export_id,))
    if not r:
        return None
    r = dict(r[0])
    return {"export_id": r["id"], "project_id": r["project_id"], "scope": r["scope"], "stage": r["stage"],
            "target_ids": json.loads(r["target_ids"] or "{}"), "format": r["format"], "mode": r["mode"], "since_rev": r["since_rev"],
            "status": r["status"], "manifest": json.loads(r["manifest"]) if r["manifest"] else None, "file_name": Path(r["rel_path"]).name if r["rel_path"] else None,
            "sha256": r["sha256"], "size": r["size"], "error": r["error"], "job_id": r["job_id"], "created_by": r["created_by"],
            "created_at": r["created_at"], "finished_at": r["finished_at"],
            "note": "匯出檔只放在你的電腦裡，不會自動寄送或上傳。"}


def file_of(export_id):
    r = db.query("SELECT rel_path, sha256, status FROM exports WHERE id=?", (export_id,))
    if not r or r[0]["status"] != "完成":
        return None
    path = db.file_path(r[0]["rel_path"])
    data = path.read_bytes()
    if _sha(data) != r[0]["sha256"]:
        raise RuleViolation("匯出檔和產生時不同（可能被改過），請重新匯出。")
    return path.name, data


worker.register(JOB_KIND, _handle, resumable=False)
