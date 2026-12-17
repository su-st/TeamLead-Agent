"""原生前端的伺服器。使用 Streamlit 已經內附的 Starlette 與 uvicorn，不需要安裝新套件。

    python web/server.py            正式模式，在 http://127.0.0.1:8600 開啟（讀寫你的資料庫）
    python web/server.py --demo     展示模式，在 http://127.0.0.1:8601 開啟（全部是模擬資料，見下方）
    python web/server.py --port 8602

展示模式：
- 資料放在暫存資料夾，每次啟動重新產生模擬資料，不讀取、不匯入、不影響你的正式資料
- 強制模擬模型（不呼叫任何外部或付費模型），清除這個程式內的 LINE、學習平台、模型金鑰環境變數，不會發通知或連外部平台
- 畫面上方一直顯示「展示模式」，審核結果標明「模擬審核（未呼叫模型）」

安全設定：
- 只聽 127.0.0.1，同一個網路的其他電腦連不到
- 檢查 Host 標頭，只接受 127.0.0.1／localhost（防止 DNS rebinding）
- 寫入只接受 POST 到 /api/，而且要帶這次啟動產生的隨機權杖（X-TeamLead-Token），Origin 也必須是本機。
  其他網站的網頁就算想偷偷送出請求，也拿不到權杖（瀏覽器不讓別的網站讀這裡的回應）
- 不載入任何外部資源，Content-Security-Policy 只允許本機
"""
import argparse
import asyncio
import json
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

DEMO = os.getenv("TEAMLEAD_DEMO") == "1"

from starlette.applications import Starlette  # noqa: E402
from starlette.middleware import Middleware  # noqa: E402
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse  # noqa: E402
from starlette.routing import Mount, Route  # noqa: E402
from starlette.staticfiles import StaticFiles  # noqa: E402

from web import validation  # noqa: E402

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
STATUS_INTERVAL = float(os.getenv("TEAMLEAD_STATUS_INTERVAL", "2"))
TOKEN = secrets.token_urlsafe(32)
MAX_UPLOAD = 15 * 1024 * 1024
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


class Guard:
    """最外層的檢查：Host 不對就拒絕，GET／HEAD 以外只接受 POST 到 /api/，每個回應加上安全標頭。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin-1").rsplit(":", 1)[0].strip("[]").lower()
        if host not in ALLOWED_HOSTS:
            return await PlainTextResponse("Host not allowed", status_code=400, headers=SECURITY_HEADERS)(scope, receive, send)
        method = scope["method"]
        if method not in ("GET", "HEAD") and not (method == "POST" and scope["path"].startswith("/api/")):
            return await PlainTextResponse("不接受這種請求。", status_code=405, headers=SECURITY_HEADERS)(scope, receive, send)

        started = []

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                started.append(1)
                raw = [(k, v) for k, v in message.get("headers", []) if k.decode().lower() not in
                       {h.lower() for h in SECURITY_HEADERS}]
                raw += [(k.encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]
                message = {**message, "headers": raw}
            await send(message)

        try:
            return await self.app(scope, receive, send_with_headers)
        except Exception as e:  # noqa: BLE001  未預期的錯誤：回一般說明，不回傳例外內容、路徑或堆疊
            print(f"網頁請求發生未預期的錯誤：{type(e).__name__}（{scope['method']} {scope['path']}）", file=sys.stderr)
            if not started:
                return await (await _unexpected(None, e))(scope, receive, send)


# 錯誤代碼與可以做的下一步（前端依 code 判斷，detail 直接顯示）
NEXT_STEPS = {
    "invalid_input": ["修改標示的欄位後再送出"],
    "bad_json": ["重新整理頁面後再試"],
    "forbidden": ["重新整理頁面取得新的權杖"],
    "unsupported_type": ["程式錯誤，請回報"],
    "too_large": ["改用較小的檔案，或分成幾份送出"],
    "not_found": ["回到上一頁重新選擇"],
    "schema_mismatch": ["關閉程式，用 python -m tools.migrate 試跑升級後再開啟"],
    "stale_write": ["重新載入最新內容", "看過最新內容後再決定要不要修改"],
    "confirmation_expired": ["重新載入最新內容", "建立新的確認"],
    "already_decided": ["重新載入這個確認，查看已經做出的決定"],
    "not_authorized": ["到 Agent 設定確認模型服務方案、授權與組員同意", "或改由你自己處理，不送外部模型"],
    "rule_violation": ["依說明處理後再試"],
    "maintenance": ["等維護完成後再操作（即時狀態會通知）"],
    "no_database": ["先用原本的程式建立專題"],
    "internal": ["稍後再試，持續發生請回報"],
}


def _err(status, error, detail, code, headers=None):
    body = {"error": error, "detail": detail, "code": code, "next_steps": NEXT_STEPS.get(code, [])}
    return JSONResponse(body, status_code=status, headers=headers)


def _input_error(e):
    return _err(422, "輸入不正確", str(e), "invalid_input")


async def _unexpected(request, exc):
    """沒有預料到的錯誤：只回傳一般說明，不回傳例外內容、路徑或堆疊。"""
    return _err(500, "執行失敗", "伺服器發生未預期的錯誤，這次的操作沒有完成。", "internal", headers=SECURITY_HEADERS)


def _error(e):
    import maintenance
    from core import confirmations, migrations, permissions
    from core.tx import RuleViolation, StaleWrite
    if isinstance(e, maintenance.MaintenanceLocked):
        return _err(503, "維護中", str(e), "maintenance")
    if isinstance(e, migrations.SchemaMismatch):
        return _err(409, "資料庫版本不相容", str(e), "schema_mismatch")
    if isinstance(e, confirmations.Expired):
        return _err(409, "資料已變動", str(e), "confirmation_expired")
    if isinstance(e, StaleWrite):  # 資料在讀取後被改過：前端要重新載入再讓使用者決定
        return _err(409, "資料已變動", str(e), "stale_write")
    if isinstance(e, permissions.PermissionDenied):
        return _err(422, "沒有授權", str(e), "not_authorized")
    if isinstance(e, confirmations.AlreadyDecided):
        return _err(422, "已經決定過", str(e), "already_decided")
    if isinstance(e, RuleViolation):
        return _err(422, "無法執行", str(e), "rule_violation")
    if isinstance(e, FileNotFoundError):
        return _err(404, "找不到資料庫", "請先用原本的程式建立專題。", "no_database")
    return _err(500, "執行失敗", "伺服器發生未預期的錯誤，這次的操作沒有完成。", "internal")


async def _run(fn, *args, **kw):
    try:
        data = await asyncio.to_thread(fn, *args, **kw)
    except Exception as e:  # noqa: BLE001  錯誤只回傳說明，不回傳內部資料
        return _error(e)
    if data is None:
        return _err(404, "找不到", "找不到這筆資料，可能已經被移除。", "not_found")
    return JSONResponse(data)


def _blocked_by_schema():
    from core import queries
    try:
        st = queries.status()
    except Exception:
        return None
    if st.get("needs_migration"):
        return _err(409, "資料庫版本不相容", (st.get("schema_problem") or "資料庫是舊版") + "（新前端不會修改資料庫）",
                    "schema_mismatch")
    return None


async def _writable(request):
    """寫入請求的檢查：權杖、Origin、內容格式。通過時回傳 JSON 內容，否則回傳錯誤回應。"""
    if request.headers.get("x-teamlead-token") != TOKEN:
        return None, _err(403, "拒絕", "缺少或錯誤的權杖，請重新整理頁面。", "forbidden")
    origin = request.headers.get("origin")
    if origin:
        host = origin.split("://", 1)[-1].rsplit(":", 1)[0]
        if host not in ALLOWED_HOSTS:
            return None, _err(403, "拒絕", "請求來自其他網站。", "forbidden")
    if "application/json" not in request.headers.get("content-type", ""):
        return None, _err(415, "拒絕", "格式不正確。", "unsupported_type")
    body = await request.body()
    if len(body) > MAX_UPLOAD * 1.4:
        return None, _err(413, "檔案太大", "上限 15 MB。", "too_large")
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return None, _err(400, "格式不正確", "請求內容不是正確的 JSON。", "bad_json")
    if not isinstance(data, dict):
        return None, _err(400, "格式不正確", "請求內容必須是 JSON 物件。", "bad_json")
    return data, None


# ---------- 讀取 ----------
async def index(request):
    return FileResponse(HERE / "static" / "index.html")


async def api_session(request):
    kind=os.getenv("TEAMLEAD_UAT") or ("Moodle" if os.getenv("TEAMLEAD_COURSE_STATION") else "")
    return JSONResponse({"token": TOKEN, "demo": DEMO, "formal":os.getenv("TEAMLEAD_FORMAL")=="1", **({"station":kind} if kind else {})})


async def api_status(request):
    from core import queries

    def run():
        return {**queries.status(), "demo": DEMO}
    return await _run(run)


def _q(name):
    async def handler(request):
        from core import queries
        blocked = _blocked_by_schema()
        if blocked:
            return blocked
        args = [int(v) for v in request.path_params.values()]
        kw = {"stage": request.query_params.get("stage")} if name == "project_detail" else {}
        if name == "metrics":
            raw = request.query_params.get("project")
            try:
                kw = {"project_id": validation.ident(raw, "專題", optional=True)}
            except validation.InputError as e:
                return _input_error(e)
        return await _run(getattr(queries, name), *args, **kw)
    return handler


def _job_detail(jid):
    """審核工作回傳審核詳情，其他工作（對話回覆、產生目標等）回傳一般的狀態與步驟。"""
    from core import jobs, review_flow
    j = jobs.get(jid)
    if not j:
        return None
    if j["kind"] == review_flow.JOB_KIND:
        return review_flow.review_detail(jid)
    return {"job": {k: j[k] for k in ("id", "kind", "title", "status", "error", "created_at", "finished_at", "attempts",
                                     "max_attempts", "project_id")},
            "cancel_requested": bool(j.get("cancel_requested")), "result": j["result"],
            "confirmation_id": (__import__("db").query("SELECT id FROM confirmations WHERE job_id=? ORDER BY id DESC LIMIT 1",
                                                       (jid,)) or [{"id": None}])[0]["id"],
            "steps": [{k: x[k] for k in ("seq", "name", "status", "detail")} for x in j["steps"]]}


async def api_job(request):
    return _blocked_by_schema() or await _run(_job_detail, int(request.path_params["jid"]))


async def api_events(request):
    """即時狀態（Server-Sent Events）：每隔幾秒送一次狀態，資料有變動時頁面會在背景重新載入。"""
    from core import queries

    from core import live
    try:
        conv = validation.ident(request.query_params.get("conversation"), "對話", optional=True)
    except validation.InputError as e:
        return _input_error(e)
    tracker = live.Tracker(conv)
    seq = [0]

    async def stream():
        last = None
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                st = {**(await asyncio.to_thread(queries.status)), "demo": DEMO}
            except Exception as e:  # noqa: BLE001
                st = {"error": type(e).__name__, "demo": DEMO}
            payload = json.dumps(st, ensure_ascii=False)
            sent = False
            if payload != last:
                yield f"event: status\ndata: {payload}\n\n"
                last, sent = payload, True
            ok = st.get("db_exists") and not st.get("maintenance") and not st.get("needs_migration") and not st.get("error")
            if ok:  # 維護中或需要升級時不讀資料庫
                try:
                    for name, data in await asyncio.to_thread(tracker.poll):
                        seq[0] += 1  # 這條連線內的序號。斷線重連後序號重新開始，請用 GET 補齊（見 API 契約第 3 節）
                        yield f"id: {seq[0]}\nevent: {name}\ndata: {json.dumps({**data, 'seq': seq[0]}, ensure_ascii=False)}\n\n"
                        sent = True
                except Exception as e:  # noqa: BLE001  同步失敗不中斷連線，下一輪再試
                    print(f"SSE 同步略過：{type(e).__name__}", file=sys.stderr)
            if not sent:
                yield ": ping\n\n"
            await asyncio.sleep(STATUS_INTERVAL)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


# ---------- 寫入（全部經過共用服務層，規則與 Streamlit 相同） ----------
async def api_submit(request):
    body, err = await _writable(request)
    if err:
        return err
    from core import review_flow
    from core.tx import RuleViolation
    import db
    tid = int(request.path_params["tid"])
    try:
        v = validation.submit(body, MAX_UPLOAD)
    except validation.InputError as e:
        return _input_error(e)

    def run():
        task = db.query("SELECT project_id FROM tasks WHERE id=?", (tid,))
        if not task:
            return None
        pid = task[0]["project_id"]

        def member(mid, field):
            if mid is None:
                return None
            rows = db.query("SELECT id, name FROM members WHERE id=? AND project_id=?", (mid, pid))
            if not rows:
                raise RuleViolation(f"「{field}」不是這個專題的成員。")
            return rows[0]
        author = member(v["author_member_id"], "作者")
        owner = member(v["owner_member_id"], "負責成員")
        jid = review_flow.submit(tid, v["name"], data=v["data"], filename=v["filename"], text=v["text"],
                                 owner_member_id=owner["id"] if owner else None, author=author["name"] if author else None,
                                 by="組長", run=False)  # 網頁只建立工作，由 worker 執行（DEC-08）
        return {"job_id": jid}
    return await _run(run)


async def api_confirm(request):
    body, err = await _writable(request)
    if err:
        return err
    from core import review_flow
    try:
        v = validation.confirm(body)
    except validation.InputError as e:
        return _input_error(e)

    def run():
        cid = review_flow.confirm(int(request.path_params["jid"]), by="組長", corrections=v["corrections"],
                                  complete=v["complete"], return_info=v["return_info"])
        return {"completion_id": cid}
    return await _run(run)


async def api_retry(request):
    body, err = await _writable(request)
    if err:
        return err
    from core import review_flow
    return await _run(lambda: {"job": review_flow.requeue(int(request.path_params["jid"]))["status"]})


def _path_text(x):
    """路徑裡的文字參數（Skill 代號、平台名稱）：只接受短的英數字與連字號，其他一律當成找不到。"""
    import re as _re
    if not isinstance(x, str) or not _re.fullmatch(r"[A-Za-z0-9_-]{1,40}", x):
        raise validation.InputError("路徑參數格式不正確。")
    return x


def _writer(validate, action):
    """共用的寫入端點：權杖與來源檢查、嚴格驗證、交給核心服務（業務規則錯誤回 422）。"""
    async def handler(request):
        body, err = await _writable(request)
        if err:
            return err
        try:
            v = validate(body)
            ids = [x if isinstance(x, int) else _path_text(x) for x in request.path_params.values()]
        except validation.InputError as e:
            return _input_error(e)
        def dispatch():
            import db
            from core.tx import RuleViolation
            pid=request.path_params.get("pid")
            for key in ("stage","from_stage","to_stage"):
                if pid and v.get(key) and not db.get_stage(int(pid),v[key]):
                    raise RuleViolation("階段不屬於該專題。")
            return action(*ids,**v)
        return await _run(dispatch)
    return handler


def _mark_item(item_id, **v):
    from core import marks
    return {"mark_id": marks.mark_item(item_id, v["mark"], "組長", note=v["note"], adjusted_text=v["adjusted_text"])}


def _mark_style(style_id, **v):
    from core import marks
    return {"mark_id": marks.mark_style(style_id, v["mark"], "組長", note=v["note"], adjusted_text=v["adjusted_text"])}


def _missed(job_id, **v):
    from core import jobs, marks
    j = jobs.get(job_id)
    if not j or j["kind"] != "成果送審":
        from core.tx import RuleViolation
        raise RuleViolation("找不到這件審核工作。")
    p = j["payload"]
    return {"missed_id": marks.report_missed(p["version_id"], p["task_id"], v["description"], "組長",
                                             criterion_id=v["criterion_id"], evidence=v["evidence"], correct_to=v["correct_to"])}


def _remap(section_id, **v):
    from core import ingest
    return {"affected_tasks": ingest.remap(section_id, v["task_id"], "組長")}


# ---------- D3：對話、統一確認、題目目標分工、檢索、設定 ----------
# 分頁 API 的每頁筆數：(預設, 上限)。API 契約與測試都以這裡為準（tests/test_d4b_api.py 會比對契約）
PAGE_SIZES = {"messages": (50, 200), "inbox": (20, 100), "notifications": (20, 100), "overview": (20, 100),
              "preferences": (20, 100)}


def _reader(fn, params=()):
    """共用的讀取端點：路徑編號 + 指定的查詢參數（嚴格驗證），資料庫需要升級時回 409。"""
    async def handler(request):
        blocked = _blocked_by_schema()
        if blocked:
            return blocked
        try:
            kw = {}
            for name, kind in params:
                raw = request.query_params.get(name)
                if kind == "id":
                    kw[name] = validation.ident(raw, name, optional=True)
                elif kind == "stage":
                    kw[name] = validation.stage(raw) if raw else None
                elif kind == "q":
                    kw[name] = validation.text(raw, "查詢", 300)
                elif kind.startswith("limit"):  # 例如 limit:20:100（預設 20，上限 100），各分頁 API 的值寫在 PAGE_SIZES
                    kw[name] = validation.page_limit(raw, *PAGE_SIZES[kind.split(":", 1)[1]])
                elif kind == "cursor":
                    kw[name] = validation.cursor(raw)
                elif kind == "flag":
                    kw[name] = raw in ("1", "true")
                elif kind == "diff_view":
                    kw[name] = validation.choice(raw, "比較內容", ("accepted", "original")) if raw else None
                elif kind == "retention_mode":
                    kw[name] = validation.choice(raw, "處理方式", ("去識別", "刪除附件與檔案")) if raw else None
                elif kind == "pref_key":
                    kw[name] = validation.text(raw, "設定", 60) if raw else None
                elif kind == "ts":
                    kw[name] = validation.timestamp(raw, name)
            ids = [x if isinstance(x, int) else _path_text(x) for x in request.path_params.values()]
        except validation.InputError as e:
            return _input_error(e)
        return await _run(lambda: fn(*ids, **kw))
    return handler


def _conversations(project=None):
    from core import chat
    return chat.conversations(project)


def _new_conversation(project_id=None, title=None):
    from core import chat
    return {"id": chat.create(project_id, title)}


def _main_conversation(pid):
    from core import chat
    if not __import__("db").get_project(pid):
        return None
    return {"id": chat.main_conversation(pid)}


def _continuity(cid, before=None):
    from core import chat
    return chat.continuity(cid, before)


def _messages(cid, before=None, limit=None, after=None, updated_since=None):
    from core import chat
    return chat.messages(cid, before=before, limit=limit, after=after, updated_since=updated_since)


def _post_message(cid, text, context, attachment_ids=()):
    from core import chat
    umid, rmid = chat.post(cid, text, context, by="組長", attachment_ids=attachment_ids)
    return {"message_id": umid, "reply_id": rmid}


# ---------- D4：附件、修改副本、版本、核驗、潤飾、規則版本、凍結 ----------
async def api_upload(request):
    body, err = await _writable(request)
    if err:
        return err
    try:
        v = validation.upload(body, MAX_UPLOAD)
    except validation.InputError as e:
        return _input_error(e)
    from core import uploads
    return await _run(lambda: uploads.save(v["data"], v["filename"], v["purpose"], by="組長", project_id=v["project_id"]))


def _upload(uid):
    from core import uploads
    import db
    return uploads.get(uid) if db.query("SELECT 1 FROM uploads WHERE id=?", (uid,)) else None


def _upload_remove(uid):
    from core import uploads
    return uploads.remove(uid, by="組長")


def _add_document(pid, upload_id, stage, doc_type):
    from core import uploads
    return {"document_id": uploads.to_document(upload_id, pid, stage, doc_type, by="組長")}


def _revise(vid, edits, review_id):
    from core import revisions
    return revisions.revise(vid, edits, by="組長", review_id=review_id)  # 重新審核由 worker 執行


def _revision(rid):
    from core import revisions
    return revisions.get(rid)


def _deliverable_versions(did):
    from core import revisions
    return revisions.versions(did)


def _diff(a, b, view=None):
    from core import revisions
    return revisions.diff(a, b, view=view or "accepted")


def _checks(vid, compare_with):
    from core import doc_checks
    return {"version_id": vid, "checks": doc_checks.run_all(vid, compare_with)}


def _verifications(vid):
    import db
    if not db.query("SELECT 1 FROM deliverable_versions WHERE id=?", (vid,)):
        return None
    return {"version_id": vid, "verifications": [dict(r) for r in db.query(
        "SELECT id, check_name, result, evidence, review_item_id, created_at FROM verifications WHERE version_id=? ORDER BY id", (vid,))]}


def _polish(vid, note):
    from core import polish
    return {"job_id": polish.request(vid, by="組長", note=note)}


def _polish_apply(jid, seqs):
    from core import polish
    return polish.apply(jid, seqs, by="組長")


def _rule_versions(rid):
    from core import rule_history
    h = rule_history.history(rid)
    return h if h["versions"] or h["exists"] else None


def _rule_scope(rid, **values):
    from core import rule_scope
    return {"confirmation_id":rule_scope.request(rid,**values)}


def _rule_rollback(rid, version_no):
    from core import rule_history
    return {"confirmation_id": rule_history.request_rollback(rid, version_no, by="組長")}


def _freeze_view(pid, stage=None):
    from core import revisions
    import db
    if not db.get_project(pid):
        return None
    stage = stage or db.get_project(pid)["current_stage"]
    f = revisions.frozen(pid, stage)
    return {"project_id": pid, "stage": stage, "frozen": bool(f), "frozen_at": f["frozen_at"] if f else None,
            "frozen_by": f["frozen_by"] if f else None, "preview": None if f else revisions.freeze_preview(pid, stage)}


def _carry_candidates(pid, from_stage=None, to_stage=None):
    from core import continuity
    import db
    if not db.get_project(pid):
        return None
    return continuity.candidates(pid, from_stage or "期中", to_stage or "期末")


def _carry(pid, from_stage, to_stage, goal_ids, task_ids, goals_base, tasks_base, note):
    from core import continuity
    return continuity.carry(pid, from_stage, to_stage, goal_ids, task_ids, goals_base, tasks_base, by="組長", note=note)


def _pkg_preview(pid, stage=None):
    from core import packages
    import db
    if not db.get_project(pid):
        return None
    stage = stage or db.get_project(pid)["current_stage"]
    return {**packages.preview(pid, stage), "stage": stage, "versions": packages.versions(pid, stage)}


def _pkg_publish(pid, stage):
    from core import packages
    return packages.publish(pid, stage, by="組長")


def _pkg_get(kid, member=None):
    from core import packages
    return packages.get(kid, member)


def _lottery(pid, stage, task_ids, member_ids, seed):
    from core import packages
    return packages.draw(pid, stage, task_ids, member_ids, seed, by="組長")


def _export(pid, scope, fmt, stage, target_ids, mode, since_rev):
    from core import exports
    return exports.request(pid, scope, fmt, stage=stage, target_ids=target_ids, mode=mode, since_rev=since_rev, by="組長")


def _export_get(eid):
    from core import exports
    return exports.get(eid)


async def api_export_download(request):
    """匯出檔下載：要帶權杖（和寫入相同），檔案只從資料資料夾讀取並核對雜湊值。"""
    if request.headers.get("x-teamlead-token") != TOKEN:
        return _err(403, "拒絕", "缺少或錯誤的權杖，請重新整理頁面。", "forbidden")
    from core import exports
    from urllib.parse import quote

    def run():
        return exports.file_of(int(request.path_params["eid"]))
    try:
        got = await asyncio.to_thread(run)
    except Exception as e:  # noqa: BLE001
        return _error(e)
    if not got:
        return _err(404, "找不到", "這個匯出還沒有完成或不存在。", "not_found")
    name, data = got
    from starlette.responses import Response
    ctype = "application/zip" if name.endswith(".zip") else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return Response(data, media_type=ctype, headers={"content-disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                                                     "cache-control": "no-store"})


def _retention_preview(pid, mode=None):
    from core import retention
    import db
    if not db.get_project(pid):
        return None
    return retention.preview(pid, mode or "去識別")


def _retention(pid, mode, include_leader):
    from core import retention
    return retention.request(pid, mode, include_leader, by="組長")


def _retention_run(rid):
    from core import retention
    return retention.get(rid)


def _agent_advice():
    from core import monitor
    return monitor.advice()


def _agents_status():
    from core import monitor
    return monitor.agents_status()


def _schedule():
    from core import monitor
    return monitor.schedule()


def _rules_list(project=None):
    from core import monitor
    return monitor.rules(project)


def _change_action(name):
    def run(pid, **values):
        from core import requirement_changes
        return getattr(requirement_changes,name)(pid,**values)
    return run


def _samples(pid, stage):
    from core import observations
    return observations.overview(pid,stage)


def _save_samples(pid, **values):
    from core import observations
    return observations.save(pid,**values)


def _pick_discussion(pid,**values):
    from core import discussion_picks
    return discussion_picks.propose(pid,**values)


def _specialist(name):
    def action(pid, **values):
        from core import specialists
        return getattr(specialists,name)(pid,**values)
    return action


def _budget_read(pid):
    from core import model_budget
    return model_budget.status(pid)


def _budget_action(name):
    def run(pid, **values):
        from core import model_budget
        return getattr(model_budget,name)(pid,**values)
    return run


def _resources():
    from core import monitor
    return monitor.resources()


def _maintenance():
    from core import monitor
    return monitor.maintenance()


def _document(did):
    from core import monitor
    return monitor.document_preview(did)


def _memory_list(project=None):
    from core import memory
    return {"items": memory.items(project, include_inactive=True)}


def _memory_add(content, kind, project_id):
    from core import memory
    return memory.get(memory.add(content, kind, project_id, by="組長"))


def _memory_update(mid, content, rev):
    from core import memory
    return memory.update(mid, content, rev)


def _memory_status(mid, active):
    from core import memory
    return memory.set_status(mid, active)


def _memory_get(mid):
    from core import memory
    return memory.get(mid)


def _prefs():
    from core import memory
    return memory.preferences()


def _pref_history(key=None, cursor=None, limit=20):
    from core import memory
    return memory.preference_history(key, cursor, limit)


def _data_source(pid):
    from core import datasource
    return datasource.summary(pid)


def _data_source_set(pid, data_type, reason, rev):
    from core import datasource
    if not __import__("db").get_project(pid):
        return None
    return datasource.set_source(pid, data_type, reason=reason, expected_rev=rev)


def _pref_set(key, value, rev):
    from core import memory
    return memory.set_preference(key, value, rev)


def _skills():
    from core import skill_registry
    return skill_registry.listing()


def _skill(slug):
    from core import skill_registry
    return skill_registry.detail(slug)


def _skill_propose(slug, content):
    from core import skill_registry
    return skill_registry.propose(slug, content, by="組長")


def _skill_test(slug, ver):
    from core import skill_registry
    return skill_registry.test(slug, ver)


def _skill_activate(slug, ver):
    from core import skill_registry
    return {"confirmation_id": skill_registry.request_activate(slug, ver)}


def _integrations():
    from core import integrations
    return integrations.all_platforms()


def _integration(platform):
    from core import integrations
    return integrations.get(platform)


def _integration_sim(platform):
    from core import integrations
    return integrations.simulate(platform)


def _integration_cred(platform, configured, hint):
    from core import integrations
    return integrations.declare_credential(platform, configured, hint)


def _integration_auth(platform, scopes):
    from core import integrations
    return {"confirmation_id": integrations.request_authorize(platform, scopes)}


def _integration_revoke(platform):
    from core import integrations
    result=integrations.revoke(platform)
    if platform=="Moodle":
        if os.getenv("TEAMLEAD_UAT")=="Ollama":
            _school(action="forget")
        else:
            _end_explore()
    return result


def _conn_status(platform):
    from core import connectors, integrations
    integrations._ensure(platform)
    result=connectors.status(platform)
    from core import formal
    if formal.enabled() and platform=="Moodle":
        from core import school_access
        from core.station_tools import SCOPES
        result["limited"]={"scope":SCOPES[platform],"ready":True}
        result["school"]=school_access.status()
    elif os.getenv("TEAMLEAD_UAT")=="Ollama" and platform in ("Moodle","Crossref"):
        from core import station_tools
        result["limited"]=station_tools.capability(platform)
        if platform=="Moodle":
            from core import school_access
            result["school"]=school_access.status()
    return result


def _conn_real_request(platform):
    from core import connectors
    return {"confirmation_id": connectors.request_real(platform)}


def _conn_real_revoke(platform):
    from core import connectors
    result=connectors.revoke_real(platform)
    if platform=="Moodle":
        if os.getenv("TEAMLEAD_UAT")=="Ollama":
            _school(action="forget")
        else:
            _end_explore()
    return result


def _conn_check(platform):
    from core import connectors
    return connectors.check_connection(platform)


def _links(pid):
    from core import connectors
    import db
    if not db.get_project(pid):
        return None
    return {"project_id": pid, "links": connectors.links(pid)}


def _shared_word(pid, **fields):
    from core import shared_word
    return shared_word.manage(pid, **fields)


def _tracking(pid, **fields):
    from core import tracked_files
    return tracked_files.record(pid, **fields)


def _link_add(pid, platform, target, stage):
    from core import connectors
    import db
    if not db.get_project(pid):
        return None
    if platform=="OneDrive" and os.getenv("TEAMLEAD_FORMAL")=="1":
        from core.tx import RuleViolation
        raise RuleViolation("Windows 安全複驗尚未通過，暫停新增外部資料夾範圍。")
    return {"link_id": connectors.add_link(pid, platform, target, stage)}


def _link_disable(lid):
    from core import connectors
    return connectors.disable_link(lid)


def _link_intake(lid):
    from core import connectors
    import db
    if not db.query("SELECT 1 FROM project_links WHERE id=?", (lid,)):
        return None
    return {"link_id": lid, "items": connectors.intake_rows(lid)}


def _link_sync(lid):
    """依平台讀取：GitHub 讀 PR 並送審、OneDrive 掃描資料夾、學習平台列出候選並建立匯入確認。都只用實際連線（要兩層授權）。"""
    from core import connectors, folder_watch, github_read, moodle_intake
    lk = connectors.link(lid)
    return {"GitHub": github_read.sync, "OneDrive": folder_watch.scan, "Moodle": moodle_intake.fetch}[lk["platform"]](lid)


def _lit(vid):
    from core import literature
    import db
    if not db.query("SELECT 1 FROM deliverable_versions WHERE id=?", (vid,)):
        return None
    return {**literature.checks(vid), "prepare": literature.prepare(vid)}


def _lit_simulate(vid):
    from core import literature
    return literature.simulate(vid)


def _lit_verify(vid):
    from core import literature
    return literature.verify(vid)


def _clashes():
    from core import coordination
    return coordination.clashes()


def _clash_apply(clash_id):
    from core import coordination
    return {"confirmation_id": coordination.request_shift(clash_id)}


def _rule_suggest(pid, content, form, reason):
    from core import coordination
    return coordination.suggest_rule(content, pid, form=form, reason=reason)


def _retention_retry(rid):
    from core import retention
    return retention.retry(rid)


def _retention_verify(rid):
    from core import retention
    import db
    if not db.query("SELECT 1 FROM retention_runs WHERE id=?", (rid,)):
        return None
    return {"run_id": rid, **retention.verify(rid)}


def _skill_variant(base, slug, name, scope, content):
    from core import skill_registry
    return skill_registry.create_variant(base, slug, name, scope, content, by="組長")


def _pr_plan(pid, stage, pulls):
    from core import pr_intake
    return pr_intake.plan(pid, stage, pulls)


def _eval_design():
    from core import evaluation_d6
    return evaluation_d6.design()


def _eval_report(pid, stage=None):
    from core import evaluation_d6
    import db
    if not db.get_project(pid):
        return None
    return evaluation_d6.report(pid, stage or db.get_project(pid)["current_stage"])


def _freeze(pid, stage):
    from core import revisions
    return {"confirmation_id": revisions.request_freeze(pid, stage, by="組長")}


def _message(mid):
    from core import chat
    return chat.get_message(mid)


def _stop(mid):
    from core import chat
    return chat.stop(mid, by="組長")


def _confirmations(project=None):
    from core import confirmations
    return confirmations.pending(project)


def _confirmation(cid):
    from core import confirmations
    return confirmations.public(cid)


def _decide(cid, approve, reason, via, rev, extra):
    from core import confirmations
    return confirmations.decide(cid, approve, by="組長", via=via, reason=reason, rev=rev, extra=extra)


def _plan(pid, stage=None):
    from core import plans
    import db as _db
    p = _db.get_project(pid)
    return plans.overview(pid, stage or p["current_stage"]) if p else None


def _topic_suggest(pid, stage, feedback):
    from core import plans
    return {"job_id": plans.request_topic_suggestions(pid, stage, feedback)}


def _topic(pid, stage, topic, note):
    from core import plans
    return {"confirmation_id": plans.propose_topic(pid, stage, topic, note, entry="任務頁")}


def _goals_generate(pid, stage, feedback):
    from core import plans
    return {"job_id": plans.request_goals(pid, stage, feedback, entry="任務頁")}


def _goals_edit(pid, stage, goals, base):
    from core import plans
    new, impact = plans.edit_goals(pid, stage, goals, base)
    return {"base": new, "impact": impact}


def _goals_confirm(pid, stage):
    from core import plans
    return {"confirmation_id": plans.request_goal_confirmation(pid, stage, entry="任務頁")}


def _goals_reopen(pid, stage):
    from core import plans
    return {"base": plans.reopen_goals(pid, stage)}


def _tasks_split(pid, stage, feedback):
    from core import plans
    return {"job_id": plans.request_split(pid, stage, feedback, entry="任務頁")}


def _tasks_edit(pid, stage, tasks, base):
    from core import plans
    new, impact = plans.edit_tasks(pid, stage, tasks, base)
    return {"base": new, "impact": impact}


def _tasks_confirm(pid, stage):
    from core import plans
    return {"confirmation_id": plans.request_task_confirmation(pid, stage, entry="任務頁")}


def _packages(pid, stage=None):
    from core import plans
    import db as _db
    p = _db.get_project(pid)
    return plans.packages(pid, stage or p["current_stage"]) if p else None


def _search(pid, q, stage=None):
    from core import retrieval
    import db as _db
    if not _db.get_project(pid):
        return None
    return {"fts5": retrieval.fts_available(), "results": retrieval.search(pid, q, stage=stage, limit=8)}


def _policy():
    from core import settings
    return settings.model_policy()


def _declare(tier, note):
    from core import settings
    return settings.declare(tier, note=note)


def _consents(pid):
    from core import settings
    return settings.consents(pid)


def _consent(mid, decision, method):
    from core import settings
    return settings.record_consent(mid, decision, method)


def _permissions():
    from core import settings
    return settings.list_permissions()


def _grant(scope, resource, note):
    if os.getenv("TEAMLEAD_UAT") and scope.startswith("real:"):
        from core.tx import RuleViolation
        raise RuleViolation("請在平台詳情另行申請實際連線確認。")
    from core import settings
    return settings.grant(scope, resource, note=note)


def _revoke(scope, resource, note):
    from core import settings
    return settings.revoke(scope, resource)


def _event(eid):
    from core import notifications
    return notifications.lifecycle(eid)


def _event_read(eid):
    from core import notifications
    notifications.mark_read(eid)
    return notifications.lifecycle(eid)


def _event_resolve(eid, status):
    from core import events, notifications
    events.resolve(eid, by="組長", status=status)
    return notifications.lifecycle(eid)


def _courses():
    from core.intake import courses
    return courses()


def _resource_policy(change):
    from core.resource_center import save
    return save(change)


def _resource_console():
    from core.resource_center import console
    return console()


def _machine():
    from core.resource_center import machine
    return machine()


def _station():
    from core import station
    return station.status()


def _station_action(**values):
    from core import station
    return station.operate(**values)


def _public_doi(doi):
    from core.station_tools import doi as lookup
    return lookup(doi)


def _catalog(**values):
    from core.provider_catalog import manage
    return manage(**values)


def _formal_models(**values):
    from core.formal import configure
    return configure(**values)


def _school(**values):
    from core.school_access import control
    return control(**values)


def _explore(**values):
    from core.course_catalog import discover
    return discover(**values)


def _end_explore():
    from core.course_catalog import close
    return close()


def _draft_analysis(text,ticket=None):
    from core import intake_analysis
    return intake_analysis.analyze(text,ticket) if ticket else intake_analysis.request(text)


def _personal_intake(**values):
    if values.get("saved"):
        from core.personal_intake import saved_files
        return saved_files()
    if "previous" in values:
        from core.intake_revision import revise
        return revise(**values)
    from core.personal_intake import propose
    return propose(**values)


def _project_preview(text, overrides, attachment_ids, course_ids,dry_run=False):
    from core import projects
    return projects.preview(text, overrides, attachment_ids, course_ids,dry_run=dry_run)


def _project_create(preview_id, rev):
    from core import confirmations
    r = confirmations.decide(preview_id, True, by="組長", via="任務頁", rev=rev)
    return {"confirmation": r, "project_id": (r.get("result") or {}).get("project_id")}


def _project_flags(pid, pinned, term_label, non_course):
    from core import projects
    return projects.set_flags(pid, pinned=pinned, term_label=term_label, non_course=non_course)


def _project_opened(pid):
    from core import projects
    return projects.opened(pid)


def _members(pid):
    from core import projects
    return projects.members(pid)


def _members_update(pid, members, base):
    from core import projects
    return projects.update_members(pid, members, base)


def _inbox(project=None, cursor=None, limit=None):
    from core import inbox
    return inbox.inbox(project, cursor, limit)


def _notification_list(unread=None, cursor=None, limit=None):
    from core import inbox
    return inbox.notification_list(bool(unread), cursor, limit)


def _notifications_read(event_ids, all_events):
    from core import inbox
    return inbox.mark_read(event_ids, all_events)


def _overview(cursor=None, limit=None):
    from core import inbox
    return inbox.overview(cursor, limit)


def _task_outputs(tid):
    from core import inbox
    return inbox.task_outputs(tid)


async def api_cancel(request):
    body, err = await _writable(request)
    if err:
        return err
    from core import worker
    return await _run(lambda: {"job": worker.request_cancel(int(request.path_params["jid"]))})


routes = [
    Route("/", index),
    Route("/api/session", api_session),
    Route("/api/status", api_status),
    Route("/api/projects", _q("list_projects")),
    Route("/api/projects/{pid:int}", _q("project_detail")),
    Route("/api/tasks/{tid:int}", _q("task_detail")),
    Route("/api/tasks/{tid:int}/execution", _q("execution")),
    Route("/api/tasks/{tid:int}/people/{mid:int}", _q("person")),
    Route("/api/updates", _q("recent_updates")),
    Route("/api/pending", _q("pending_events")),
    Route("/api/jobs/{jid:int}", api_job),
    Route("/api/events", api_events),
    Route("/api/tasks/{tid:int}/submit", api_submit, methods=["POST"]),
    Route("/api/jobs/{jid:int}/confirm", api_confirm, methods=["POST"]),
    Route("/api/jobs/{jid:int}/retry", api_retry, methods=["POST"]),
    Route("/api/jobs/{jid:int}/cancel", api_cancel, methods=["POST"]),
    Route("/api/jobs/{jid:int}/missed", _writer(validation.missed, _missed), methods=["POST"]),
    Route("/api/review-items/{iid:int}/mark", _writer(validation.mark, _mark_item), methods=["POST"]),
    Route("/api/style-suggestions/{sid:int}/mark", _writer(validation.mark, _mark_style), methods=["POST"]),
    Route("/api/sections/{sid:int}/remap", _writer(validation.remap, _remap), methods=["POST"]),
    Route("/api/metrics", _q("metrics")),
    Route("/api/overview", _reader(_overview, [("cursor", "cursor"), ("limit", "limit:overview")])),
    Route("/api/inbox", _reader(_inbox, [("project", "id"), ("cursor", "cursor"), ("limit", "limit:inbox")])),
    Route("/api/notifications", _reader(_notification_list, [("unread", "flag"), ("cursor", "cursor"), ("limit", "limit:notifications")])),
    Route("/api/notifications/read", _writer(validation.mark_read, _notifications_read), methods=["POST"]),
    Route("/api/resources/console", _reader(_resource_console)),
    Route("/api/resources/machine", _reader(_machine)),
    Route("/api/resources/policy", _writer(validation.resource_policy,_resource_policy),methods=["POST"]),
    Route("/api/formal/models", _writer(validation.formal_models,_formal_models),methods=["POST"]),
    Route("/api/station", _reader(_station)),
    Route("/api/station/public-doi", _writer(validation.public_doi,_public_doi),methods=["POST"]),
    Route("/api/station/catalog", _writer(validation.catalog,_catalog),methods=["POST"]),
    Route("/api/station/control", _writer(validation.station,_station_action),methods=["POST"]),
    Route("/api/intake/personal",_writer(validation.personal_intake,_personal_intake),methods=["POST"]),
    Route("/api/intake/analysis",_writer(validation.draft_analysis,_draft_analysis),methods=["POST"]),
    Route("/api/intake/courses", _reader(_courses)),
    Route("/api/intake/moodle/session", _writer(validation.school,_school),methods=["POST"]),
    Route("/api/intake/moodle", _writer(validation.course_lookup,_explore),methods=["POST"]),
    Route("/api/intake/moodle/close", _writer(validation.empty,_end_explore),methods=["POST"]),
    Route("/api/projects/preview", _writer(validation.project_preview, _project_preview), methods=["POST"]),
    Route("/api/projects/create", _writer(validation.project_create, _project_create), methods=["POST"]),
    Route("/api/projects/{pid:int}/flags", _writer(validation.project_flags, _project_flags), methods=["POST"]),
    Route("/api/projects/{pid:int}/opened", _writer(validation.empty, _project_opened), methods=["POST"]),
    Route("/api/projects/{pid:int}/members", _reader(_members)),
    Route("/api/projects/{pid:int}/members/update", _writer(validation.members, _members_update), methods=["POST"]),
    Route("/api/tasks/{tid:int}/outputs", _reader(_task_outputs)),
    Route("/api/conversations", _reader(_conversations, [("project", "id")])),
    Route("/api/conversations/new", _writer(validation.conversation, _new_conversation), methods=["POST"]),
    Route("/api/projects/{pid:int}/conversation", _writer(validation.empty, _main_conversation), methods=["POST"]),
    Route("/api/conversations/{cid:int}/continuity", _reader(_continuity, [("before", "id")])),
    Route("/api/conversations/{cid:int}/messages", _reader(_messages, [("before", "id"), ("limit", "limit:messages"), ("after", "id"),
                                                                      ("updated_since", "ts")])),
    Route("/api/conversations/{cid:int}/messages/send", _writer(validation.message_d4, _post_message), methods=["POST"]),
    Route("/api/messages/{mid:int}", _reader(_message)),
    Route("/api/messages/{mid:int}/stop", _writer(validation.empty, _stop), methods=["POST"]),
    Route("/api/confirmations", _reader(_confirmations, [("project", "id")])),
    Route("/api/confirmations/{cid:int}", _reader(_confirmation)),
    Route("/api/confirmations/{cid:int}/decide", _writer(validation.decide, _decide), methods=["POST"]),
    Route("/api/projects/{pid:int}/plan", _reader(_plan, [("stage", "stage")])),
    Route("/api/projects/{pid:int}/topic/suggest", _writer(validation.stage_feedback, _topic_suggest), methods=["POST"]),
    Route("/api/projects/{pid:int}/topic", _writer(validation.topic, _topic), methods=["POST"]),
    Route("/api/projects/{pid:int}/goals/generate", _writer(validation.stage_feedback, _goals_generate), methods=["POST"]),
    Route("/api/projects/{pid:int}/goals", _writer(validation.goals, _goals_edit), methods=["POST"]),
    Route("/api/projects/{pid:int}/goals/confirm", _writer(validation.stage_only, _goals_confirm), methods=["POST"]),
    Route("/api/projects/{pid:int}/goals/reopen", _writer(validation.stage_only, _goals_reopen), methods=["POST"]),
    Route("/api/projects/{pid:int}/tasks/split", _writer(validation.stage_feedback, _tasks_split), methods=["POST"]),
    Route("/api/projects/{pid:int}/tasks", _writer(validation.tasks, _tasks_edit), methods=["POST"]),
    Route("/api/projects/{pid:int}/tasks/confirm", _writer(validation.stage_only, _tasks_confirm), methods=["POST"]),
    Route("/api/projects/{pid:int}/packages", _reader(_packages, [("stage", "stage")])),
    Route("/api/projects/{pid:int}/search", _reader(_search, [("q", "q"), ("stage", "stage")])),
    Route("/api/projects/{pid:int}/consents", _reader(_consents)),
    Route("/api/members/{mid:int}/external-consent", _writer(validation.consent, _consent), methods=["POST"]),
    Route("/api/settings/model-policy", _reader(_policy)),
    Route("/api/settings/model-policy/declare", _writer(validation.tier, _declare), methods=["POST"]),
    Route("/api/permissions", _reader(_permissions)),
    Route("/api/permissions/grant", _writer(validation.permission, _grant), methods=["POST"]),
    Route("/api/permissions/revoke", _writer(validation.permission, _revoke), methods=["POST"]),
    Route("/api/events/{eid:int}", _reader(_event)),
    Route("/api/events/{eid:int}/read", _writer(validation.empty, _event_read), methods=["POST"]),
    Route("/api/events/{eid:int}/resolve", _writer(validation.event_resolve, _event_resolve), methods=["POST"]),
    Route("/api/uploads", api_upload, methods=["POST"]),
    Route("/api/uploads/{uid:int}", _reader(_upload)),
    Route("/api/uploads/{uid:int}/remove", _writer(validation.empty, _upload_remove), methods=["POST"]),
    Route("/api/projects/{pid:int}/documents", _writer(validation.add_document, _add_document), methods=["POST"]),
    Route("/api/versions/{vid:int}/revise", _writer(validation.revise, _revise), methods=["POST"]),
    Route("/api/revisions/{rid:int}", _reader(_revision)),
    Route("/api/deliverables/{did:int}/versions", _reader(_deliverable_versions)),
    Route("/api/versions/{a:int}/diff/{b:int}", _reader(_diff, [("view", "diff_view")])),
    Route("/api/versions/{vid:int}/checks", _writer(validation.checks, _checks), methods=["POST"]),
    Route("/api/versions/{vid:int}/verifications", _reader(_verifications)),
    Route("/api/versions/{vid:int}/polish", _writer(validation.polish, _polish), methods=["POST"]),
    Route("/api/jobs/{jid:int}/polish/apply", _writer(validation.polish_apply, _polish_apply), methods=["POST"]),
    Route("/api/rules/{rid:int}/versions", _reader(_rule_versions)),
    Route("/api/rules/{rid:int}/scope", _writer(validation.rule_scope, _rule_scope), methods=["POST"]),
    Route("/api/rules/{rid:int}/rollback", _writer(validation.rule_rollback, _rule_rollback), methods=["POST"]),
    Route("/api/projects/{pid:int}/freeze", _reader(_freeze_view, [("stage", "stage")])),
    Route("/api/projects/{pid:int}/freeze/request", _writer(validation.stage_only, _freeze), methods=["POST"]),
    Route("/api/projects/{pid:int}/carry-over", _reader(_carry_candidates, [("from_stage", "stage"), ("to_stage", "stage")])),
    Route("/api/projects/{pid:int}/carry-over/apply", _writer(validation.carry, _carry), methods=["POST"]),
    Route("/api/projects/{pid:int}/packages/v2", _reader(_pkg_preview, [("stage", "stage")])),
    Route("/api/projects/{pid:int}/packages/publish", _writer(validation.stage_only, _pkg_publish), methods=["POST"]),
    Route("/api/packages/{kid:int}", _reader(_pkg_get, [("member", "id")])),
    Route("/api/projects/{pid:int}/tasks/lottery", _writer(validation.lottery, _lottery), methods=["POST"]),
    Route("/api/projects/{pid:int}/exports", _writer(validation.export, _export), methods=["POST"]),
    Route("/api/exports/{eid:int}", _reader(_export_get)),
    Route("/api/exports/{eid:int}/download", api_export_download),
    Route("/api/projects/{pid:int}/retention/preview", _reader(_retention_preview, [("mode", "retention_mode")])),
    Route("/api/projects/{pid:int}/retention", _writer(validation.retention, _retention), methods=["POST"]),
    Route("/api/retention-runs/{rid:int}", _reader(_retention_run)),
    Route("/api/agents/advice", _reader(_agent_advice)),
    Route("/api/agents/status", _reader(_agents_status)),
    Route("/api/schedule", _reader(_schedule)),
    Route("/api/rules", _reader(_rules_list, [("project", "id")])),
    Route("/api/projects/{pid:int}/requirement-changes", _reader(_change_action("history"), [("before","id")])),
    Route("/api/projects/{pid:int}/requirement-changes/preview", _writer(validation.change_request, _change_action("preview")), methods=["POST"]),
    Route("/api/projects/{pid:int}/requirement-changes/propose", _writer(lambda b:validation.change_request(b,True), _change_action("propose")), methods=["POST"]),
    Route("/api/projects/{pid:int}/specialists", _reader(_specialist("overview"))),
    Route("/api/projects/{pid:int}/specialists", _writer(validation.specialist,_specialist("submit")), methods=["POST"]),
    Route("/api/projects/{pid:int}/specialists/cancel", _writer(validation.cancel_group,_specialist("cancel_group")), methods=["POST"]),
    Route("/api/projects/{pid:int}/specialists/pick", _writer(validation.discussion_selection,_pick_discussion), methods=["POST"]),
    Route("/api/projects/{pid:int}/specialists/learn", _writer(validation.learning_choice,_specialist("propose_rule")), methods=["POST"]),
    Route("/api/projects/{pid:int}/specialists/arbitrate", _writer(validation.arbitration,_specialist("arbitrate")), methods=["POST"]),
    Route("/api/projects/{pid:int}/model-budget", _reader(_budget_read)),
    Route("/api/projects/{pid:int}/model-budget/request", _writer(validation.budget_plan, _budget_action("request")), methods=["POST"]),
    Route("/api/projects/{pid:int}/model-budget/revoke", _writer(validation.budget_revoke, _budget_action("revoke")), methods=["POST"]),
    Route("/api/projects/{pid:int}/model-budget/simulate", _writer(validation.budget_simulate, _budget_action("simulate")), methods=["POST"]),
    Route("/api/resources", _reader(_resources)),
    Route("/api/maintenance", _reader(_maintenance)),
    Route("/api/documents/{did:int}", _reader(_document)),
    Route("/api/retention-runs/{rid:int}/retry", _writer(validation.empty, _retention_retry), methods=["POST"]),
    Route("/api/retention-runs/{rid:int}/verify", _reader(_retention_verify)),
    Route("/api/memory", _reader(_memory_list, [("project", "id")])),
    Route("/api/memory/add", _writer(validation.memory_add, _memory_add), methods=["POST"]),
    Route("/api/memory/{mid:int}", _reader(_memory_get)),
    Route("/api/memory/{mid:int}/update", _writer(validation.memory_update, _memory_update), methods=["POST"]),
    Route("/api/memory/{mid:int}/status", _writer(validation.memory_status, _memory_status), methods=["POST"]),
    Route("/api/preferences", _reader(_prefs)),
    Route("/api/preferences/update", _writer(validation.preference, _pref_set), methods=["POST"]),
    Route("/api/preferences/history", _reader(_pref_history, [("key", "pref_key"), ("cursor", "cursor"), ("limit", "limit:preferences")])),
    Route("/api/projects/{pid:int}/data-source", _reader(_data_source)),
    Route("/api/projects/{pid:int}/data-source/update", _writer(validation.data_source, _data_source_set), methods=["POST"]),
    Route("/api/skills", _reader(_skills)),
    Route("/api/skills/{slug:str}", _reader(_skill)),
    Route("/api/skills/{slug:str}/propose", _writer(validation.skill_propose, _skill_propose), methods=["POST"]),
    Route("/api/skills/{slug:str}/versions/{ver:int}/test", _writer(validation.empty, _skill_test), methods=["POST"]),
    Route("/api/skills/{slug:str}/versions/{ver:int}/activate", _writer(validation.empty, _skill_activate), methods=["POST"]),
    Route("/api/integrations", _reader(_integrations)),
    Route("/api/integrations/{platform:str}", _reader(_integration)),
    Route("/api/integrations/{platform:str}/simulate", _writer(validation.empty, _integration_sim), methods=["POST"]),
    Route("/api/integrations/{platform:str}/credential", _writer(validation.integration_credential, _integration_cred), methods=["POST"]),
    Route("/api/integrations/{platform:str}/authorize", _writer(validation.integration_authorize, _integration_auth), methods=["POST"]),
    Route("/api/integrations/{platform:str}/revoke", _writer(validation.empty, _integration_revoke), methods=["POST"]),
    Route("/api/integrations/{platform:str}/status", _reader(_conn_status)),
    Route("/api/integrations/{platform:str}/real/request", _writer(validation.empty, _conn_real_request), methods=["POST"]),
    Route("/api/integrations/{platform:str}/real/revoke", _writer(validation.empty, _conn_real_revoke), methods=["POST"]),
    Route("/api/integrations/{platform:str}/connection-check", _writer(validation.empty, _conn_check), methods=["POST"]),
    Route("/api/projects/{pid:int}/shared-word", _writer(validation.shared_word, _shared_word), methods=["POST"]),
    Route("/api/projects/{pid:int}/tracking", _writer(validation.tracking, _tracking), methods=["POST"]),
    Route("/api/projects/{pid:int}/links", _reader(_links)),
    Route("/api/projects/{pid:int}/links/add", _writer(validation.project_link, _link_add), methods=["POST"]),
    Route("/api/links/{lid:int}/disable", _writer(validation.empty, _link_disable), methods=["POST"]),
    Route("/api/links/{lid:int}/intake", _reader(_link_intake)),
    Route("/api/links/{lid:int}/sync", _writer(validation.empty, _link_sync), methods=["POST"]),
    Route("/api/versions/{vid:int}/literature", _reader(_lit)),
    Route("/api/versions/{vid:int}/literature/simulate", _writer(validation.empty, _lit_simulate), methods=["POST"]),
    Route("/api/versions/{vid:int}/literature/verify", _writer(validation.empty, _lit_verify), methods=["POST"]),
    Route("/api/crosscourse", _reader(_clashes)),
    Route("/api/crosscourse/apply", _writer(validation.clash_apply, _clash_apply), methods=["POST"]),
    Route("/api/projects/{pid:int}/rules/suggest", _writer(validation.rule_suggest, _rule_suggest), methods=["POST"]),
    Route("/api/skills/{slug:str}/variants", _writer(validation.skill_variant, _skill_variant), methods=["POST"]),
    Route("/api/projects/{pid:int}/github/pr-plan", _writer(validation.pr_plan, _pr_plan), methods=["POST"]),
    Route("/api/projects/{pid:int}/observations", _reader(_samples,[("stage","stage")])),
    Route("/api/projects/{pid:int}/observations", _writer(validation.observations,_save_samples), methods=["POST"]),
    Route("/api/evaluation/design", _reader(_eval_design)),
    Route("/api/projects/{pid:int}/evaluation", _reader(_eval_report, [("stage", "stage")])),
    Route("/api/projects/{pid:int}/legacy-reviews", _q("legacy_reviews")),
    Route("/api/legacy-reviews/{sid:int}", _q("legacy_review")),
    Mount("/static", app=StaticFiles(directory=HERE / "static"), name="static"),
]
# 網頁框架：D2 起預設 FastAPI（DEC-03，套件已審查並在 Windows 安裝驗證）。設定 TEAMLEAD_WEB_FRAMEWORK=starlette 可以改回 Starlette。
# 沒有安裝 FastAPI 時直接報錯，不會自動改用其他框架。
# 兩者使用同一組路由、同一個安全中介層與同一套驗證（web/validation.py），核心不經過框架。
FRAMEWORK = os.getenv("TEAMLEAD_WEB_FRAMEWORK", "fastapi").lower()
NO_TELEMETRY = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False, "auto_configure": False}


def create_app(framework=None):
    framework = (framework or FRAMEWORK).lower()
    async def not_found(request, exc):
        if request.url.path.startswith("/api/"):  # API 一律回 JSON 錯誤格式，兩種框架相同
            return _err(404, "找不到", "沒有這個 API 路徑。", "not_found")
        return PlainTextResponse("Not Found", status_code=404)
    common = dict(routes=routes, middleware=[Middleware(Guard)], exception_handlers={404: not_found})
    if framework == "fastapi":
        from fastapi import FastAPI  # 需要另外核准安裝，沒有安裝時直接報錯，不會改用其他套件
        # 關閉自動文件頁（會載入外部資源）與內建遙測（不送出任何紀錄，也不記錄例外內容）
        return FastAPI(docs_url=None, redoc_url=None, openapi_url=None, telemetry=dict(NO_TELEMETRY), **common)
    if framework != "starlette":
        raise SystemExit(f"不認得的網頁框架設定：{framework}")
    return Starlette(**common)


app = create_app()


SECRET_ENV = ("GEMINI", "GOOGLE", "LINE", "MOODLE", "API_KEY", "TOKEN", "SECRET", "PASSWORD")


def prepare_demo():
    """展示模式：在暫存資料夾建立模擬資料，強制模擬模型，清掉這個程式裡的金鑰與帳號環境變數。
    必須在載入 db 之前呼叫（db 在載入時決定資料資料夾）。"""
    for k in list(os.environ):
        if any(s in k.upper() for s in SECRET_ENV):
            os.environ.pop(k)
    folder = Path(tempfile.mkdtemp(prefix="teamlead_demo_")) / "data"
    os.environ["TEAMLEAD_DATA_DIR"] = str(folder)
    os.environ["LLM_MOCK"] = "1"
    os.environ["TEAMLEAD_DEMO"] = "1"
    os.environ["TEAMLEAD_NO_NOTIFY"] = "1"
    return folder


def main(argv=None):
    global DEMO
    ap = argparse.ArgumentParser(description="組長小助理 原生前端")
    ap.add_argument("--port", type=int)
    ap.add_argument("--demo", action="store_true", help="展示模式：模擬資料、模擬模型、不發通知、不碰正式資料")
    a = ap.parse_args(argv)
    if a.demo:
        folder = prepare_demo()
        DEMO = True
        import db
        real = (ROOT / "data").resolve()
        assert db.DATA_DIR.resolve() != real and real not in db.DATA_DIR.resolve().parents, "展示模式不能使用正式資料夾"
        from web import demo_seed
        demo_seed.seed()
        print(f"展示模式：模擬資料放在 {folder}（關閉後可以刪除），不會讀寫你的正式資料，不會呼叫模型或發通知。")
    import uvicorn
    import db
    import maintenance
    port = a.port or (8601 if a.demo else 8600)
    if not a.demo:
        maintenance.register_process(db.DATA_DIR, "新前端伺服器")
    print(f"組長小助理 新前端{'（展示模式）' if a.demo else ''}：http://127.0.0.1:{port}　關閉請按 Ctrl+C")
    from core import worker
    bg = None
    if os.getenv("TEAMLEAD_WORKER", "embedded") != "external":  # external：另外用 python -m tools.run_worker 執行
        bg = worker.Worker()
        bg.start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, server_header=False)
    finally:
        if bg:
            bg.stop()
        if a.demo:
            shutil.rmtree(db.DATA_DIR.parent, ignore_errors=True)


if __name__ == "__main__":
    main()
