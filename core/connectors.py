"""外部平台的實際連線層（D6a）。

授權分兩層，缺一不可：
1. 平台授權（core/integrations：組長表示已自己設定帳號，並在統一確認核准範圍）
2. 實際連線授權（real:平台，另一筆統一確認 integration.real）。核准前一律不連線、不送出任何資料

另外：
- 每個專題要由組長加入讀取範圍（project_links），沒有加入的儲存庫、資料夾、課程不讀
- 測試與模擬一律用注入的假傳輸（FakeTransport），結果標示模擬，不寫成實際查證或實際連線成功
- 權杖只在送出請求的當下從環境變數讀取，不寫進資料庫、紀錄、回應或錯誤訊息
- status() 把授權、模擬、連線、查證四種結果分開回傳，附時間與失敗原因
"""
import json
import os
import re
import urllib.request
from pathlib import Path

import db
from core import confirmations, integrations, netguard, permissions
from core.tx import RuleViolation, StaleWrite, transaction

REAL = {"Crossref": "real:Crossref", "GitHub": "real:GitHub", "Moodle": "real:Moodle"}
HOSTS = {"Crossref": "api.crossref.org", "GitHub": "api.github.com"}
TIMEOUT = 20
EVENT_KINDS = {"授權": "authorization", "撤銷": "authorization", "模擬測試": "simulation", "連線檢查": "connection",
               "讀取": "connection", "查證": "verification", "拒絕": "refused"}


class FakeTransport:
    """隔離測試用：回傳預先準備的資料，不連網。responses 是 {(路徑, 參數 JSON): 回應} 或可呼叫的函式。"""
    simulated = True

    def __init__(self, platform, responses):
        self.platform, self.responses, self.requests = platform, responses, []

    def get(self, path, params=None):
        self.requests.append((path, dict(params or {})))
        r = self.responses(path, params or {}) if callable(self.responses) else self.responses.get(path)
        if isinstance(r, Exception):
            raise r
        return r


class HttpTransport:
    """實際連線（只在兩層授權都核准後建立）。只連固定的主機、只用 https、只做 GET。"""
    simulated = False

    def __init__(self, platform):
        if platform not in HOSTS:
            raise RuleViolation(f"{platform} 沒有實際連線的實作。")
        self.platform, self.host = platform, HOSTS[platform]

    def _headers(self):
        h = {"Accept": "application/json", "User-Agent": "TeamLeadAgent/1.0"}
        if self.platform == "GitHub":
            token = os.getenv("GITHUB_TOKEN") or ""
            if not token:
                raise RuleViolation("沒有設定 GITHUB_TOKEN（請在 .env 設定唯讀權杖，不要貼到對話裡）。")
            h["Authorization"] = "Bearer " + token
            h["X-GitHub-Api-Version"] = "2022-11-28"
        if self.platform == "Crossref" and os.getenv("CROSSREF_MAILTO"):
            h["User-Agent"] += " (mailto:" + os.getenv("CROSSREF_MAILTO") + ")"
        return h

    def get(self, path, params=None):
        import ssl
        import urllib.error
        import urllib.parse
        import urllib.request
        # D6b：每次送出前重新檢查環境與授權（撤回後的請求一律拒絕）。已經送出的單次請求最多等 TIMEOUT 秒，無法中途收回
        ok, why = can_send(self.platform)
        if not ok:
            raise RuleViolation(why)
        if not path.startswith("/") or ".." in path or "//" in path:
            raise RuleViolation("請求路徑不正確。")
        url = f"https://{self.host}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({})] if os.getenv("TEAMLEAD_UAT") else []),_NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        try:
            with opener.open(req, timeout=TIMEOUT) as resp:  # 主機固定、只用 https、驗證憑證、不跟隨重新導向
                if urllib.parse.urlparse(resp.geturl()).hostname != self.host:
                    raise ConnectionError(f"{self.platform} 回應來自其他主機，已停止")
                raw=resp.read(2_097_153) if os.getenv("TEAMLEAD_UAT") else resp.read()
                if os.getenv("TEAMLEAD_UAT") and len(raw)>2_097_152:
                    raise RuleViolation("回應超出測試限制。")
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise ConnectionError(f"{self.platform} 回應 {e.code}") from None  # 不帶回應內容與標頭，避免夾帶權杖
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ConnectionError(f"連不到 {self.platform}（{type(e).__name__}）") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟隨重新導向：避免權杖或查詢內容被帶到沒有授權的主機。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ConnectionError(f"伺服器要求重新導向（{code}），已停止，不跟隨")


def authorized(platform):
    """兩層授權是否都核准（不管目前環境）。"""
    return platform in REAL and integrations.mode(platform) == "已授權" and permissions.allowed(REAL[platform])


def can_send(platform):
    """目前能不能實際送出：(可以, 原因)。模擬、展示、隔離測試環境一律不行（D6b）。"""
    if netguard.isolated():
        return False, netguard.reason()
    import os
    if os.getenv("TEAMLEAD_UAT")=="Ollama" and platform in ("Moodle","Crossref"):
        from core import station,station_tools
        if station._lane.get()!=platform:
            return False,("請由新增專題完成校方政策與本人唯讀確認。" if platform=="Moodle" else "僅能從服務詳情核准單筆公開 DOI。")
        try:
            station_tools.access(platform)
        except RuleViolation as exc:
            return False,str(exc)
    elif os.getenv("TEAMLEAD_UAT") or (os.getenv("TEAMLEAD_COURSE_STATION") and platform!="Moodle"):
        return False,"此測試站禁止其他平台連線。"
    if not authorized(platform):
        return False, f"{platform} 還沒有完成平台授權與實際連線授權，不會連線、不會送出任何資料。"
    return True, None


def real_allowed(platform):
    """D6b：要兩層授權都核准，而且不是模擬、展示或隔離測試環境。"""
    return can_send(platform)[0]


def transport(platform, fake=None):
    """取得傳輸。給 fake 就用假傳輸（模擬），否則要能實際送出才建立連線。送出前還會再檢查一次。"""
    if fake is not None:
        return fake
    ok, why = can_send(platform)
    if not ok:
        raise RuleViolation(why)
    return HttpTransport(platform)


def record(platform, kind, detail, simulated, by="系統"):
    with transaction() as c:
        integrations._event(c, platform, kind, detail, simulated=simulated, by=by)


def request_real(platform, by="組長"):
    """申請實際連線授權（統一確認）。平台授權要先完成。"""
    if platform not in REAL:
        raise RuleViolation(f"{platform} 沒有實際連線的實作（可以用：{'、'.join(REAL)}）。")
    if integrations.mode(platform) != "已授權":
        raise RuleViolation("請先完成平台授權（表示已設定帳號，並核准授權範圍），再申請實際連線。")
    if authorized(platform):
        raise RuleViolation("這個平台已經核准實際連線。")
    if os.getenv("TEAMLEAD_UAT"):
        from core import station_tools
        if platform not in station_tools.SCOPES or integrations.get(platform)["scopes"]!=[station_tools.SCOPES[platform]]:
            raise RuleViolation("請核准測試站的限定唯讀範圍。")
    rv = integrations.REVIEW[platform]
    rev = integrations.get(platform)["rev"]
    return confirmations.request("integration.real", f"允許實際連線 {platform}", {"platform": platform, "rev": rev},
                                 project_id=None, source_entry="任務頁",
                                 impact=[f"會連線到：{rv['endpoint']}", f"會送出：{rv['data_sent']}", f"費用：{rv['cost']}",
                                         f"本機對外：{rv['local_exposure']}", "核准後才會第一次連線，隨時可以撤回"])


def _real_check(p):
    r = db.query("SELECT rev, mode FROM integrations WHERE platform=?", (p["platform"],))
    if not r or r[0]["rev"] != p["rev"] or r[0]["mode"] != "已授權":
        raise StaleWrite("平台授權在確認之後有變動，請重新申請。")


def _real_exec(p, by):
    with transaction() as c:
        confirmations.guard(c)
    permissions.grant(REAL[p["platform"]], by=by, note="統一確認核准實際連線")
    record(p["platform"], "授權", {"real": True}, simulated=False, by=by)
    return {"platform": p["platform"], "real": True}


def revoke_real(platform, by="組長"):
    if platform not in REAL:
        raise RuleViolation(f"沒有這個平台：{platform}")
    permissions.revoke(REAL[platform], by=by)
    record(platform, "撤銷", {"real": True}, simulated=False, by=by)
    return status(platform)


def check_connection(platform, fake=None, by="組長"):
    """連線檢查：實際連線一次最小的查詢（或用假傳輸模擬），結果與失敗原因分開記錄。"""
    t = transport(platform, fake)
    path, params = {"Crossref": ("/works", {"rows": 0}), "GitHub": ("/rate_limit", None)}.get(platform, (None, None))
    if not path:
        raise RuleViolation(f"{platform} 沒有連線檢查。")
    try:
        t.get(path, params)
        ok, why = True, None
    except (ConnectionError, RuleViolation) as e:
        ok, why = False, str(e)
    record(platform, "連線檢查", {"ok": ok, "reason": why}, simulated=t.simulated, by=by)
    return {"platform": platform, "ok": ok, "reason": why, "simulated": t.simulated, "checked_at": db.now()}


def status(platform):
    """授權、模擬、連線、查證分開回傳。模擬的結果永遠不會出現在連線或查證欄位。"""
    r = integrations.get(platform)
    rows = db.query("SELECT kind, detail, simulated, created_at FROM integration_events WHERE platform=? ORDER BY id DESC", (platform,))

    def last(kinds, simulated=None):
        for e in rows:
            if e["kind"] in kinds and (simulated is None or bool(e["simulated"]) == simulated):
                d = json.loads(e["detail"]) if e["detail"] and e["detail"].startswith(("{", "[")) else e["detail"]
                return {"at": e["created_at"], "detail": d, "simulated": bool(e["simulated"])}
        return None
    conn = last({"連線檢查", "讀取"}, simulated=False)
    def succeeded(e):
        if e["simulated"] or e["kind"] not in ("連線檢查","讀取") or platform not in REAL:
            return False
        try:
            detail=json.loads(e["detail"])
        except (TypeError,ValueError):
            return False
        return isinstance(detail,dict) and detail.get("ok") is True
    ever = any(succeeded(e) for e in rows)
    return {"platform": platform,
            "authorization": {"mode": r["mode"], "scopes": r["scopes"], "credential_state": r["credential_state"],
                              "authorized_at": r["authorized_at"], "revoked_at": r["revoked_at"],
                              "real_connection_allowed": authorized(platform)},
            "simulation": last({"模擬測試", "連線檢查", "讀取", "查證"}, simulated=True),
            "connection": conn or {"at": None, "detail": "還沒有實際連線過", "simulated": False},
            "verification": last({"查證"}, simulated=False) or {"at": None, "detail": "還沒有實際查證結果", "simulated": False},
            "real_verified": ever,
            "ever_connected_ok": ever,
            "currently_authorized": authorized(platform),
            "can_connect_now": can_send(platform)[0],
            "blocked_reason": can_send(platform)[1],
            "note": "模擬結果只說明程式流程，不代表實際連線或查證成功"}


# ---------- 專題的讀取範圍 ----------
REPO = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")


def _check_target(platform, target):
    target = (target or "").strip()
    if platform == "GitHub":
        if not REPO.match(target) or target.endswith((".", ".git")):
            raise RuleViolation("GitHub 儲存庫請寫成 擁有者/名稱（例如 my-team/final-project）。")
        return target
    if platform == "Moodle":
        if not target.isdigit():
            raise RuleViolation("學習平台課程請填課程編號（數字）。")
        return target
    if platform == "OneDrive":
        p = Path(target)
        if not p.is_absolute():
            raise RuleViolation("請填同步資料夾的完整路徑。")
        if p.anchor.startswith(chr(92)*2):
            raise RuleViolation("只允許本機同步目錄")
        if p.resolve() != p.absolute():
            raise RuleViolation("不可將連結或 junction 作為授權範圍")
        p = p.resolve()
        if not p.is_dir():
            raise RuleViolation("找不到這個資料夾，或它不是資料夾。")
        app = Path(__file__).resolve().parent.parent
        for inside in (db.DATA_DIR.resolve(), app):
            if p == inside or inside in p.parents or p in inside.parents:
                raise RuleViolation("不能使用程式或資料庫所在的資料夾，請指定專題的同步子資料夾。")
        if p == Path(p.anchor) or p == Path.home():
            raise RuleViolation("範圍太大，請指定專題用的子資料夾，不要整個磁碟或使用者資料夾。")
        return str(p)
    raise RuleViolation(f"{platform} 不支援專題讀取範圍。")


def add_link(project_id, platform, target, stage=None, by="組長"):
    if not db.get_project(project_id):
        raise RuleViolation("找不到這個專題。")
    target = _check_target(platform, target)
    with transaction() as c:
        row = c.execute("SELECT id FROM project_links WHERE project_id=? AND platform=? AND target=? AND disabled_at IS NULL",
                        (project_id, platform, target)).fetchone()
        if row:
            return row[0]
        lid = c.execute("INSERT INTO project_links (project_id, platform, target, stage, added_by, added_at) VALUES (?,?,?,?,?,?)",
                        (project_id, platform, target, stage, by, db.now())).lastrowid
        if platform=="OneDrive":
            st=Path(target).stat()
            if not st.st_ino:
                raise RuleViolation("無法識別授權資料夾")
            integrations._event(c,platform,f"範圍身分:{lid}",[st.st_dev,st.st_ino],simulated=False,by=by)
        c.execute("INSERT INTO logs (project_id, stage, ts, actor, action, result) VALUES (?,?,?,?,?,?)",
                  (project_id, stage, db.now(), by, "加入平台讀取範圍", platform))
        return lid


def disable_link(link_id, by="組長"):
    with transaction() as c:
        cur = c.execute("UPDATE project_links SET disabled_at=? WHERE id=? AND disabled_at IS NULL", (db.now(), link_id))
        if cur.rowcount != 1:
            raise RuleViolation("找不到這個讀取範圍，或已經停用。")
    return {"link_id": link_id, "disabled": True}


def links(project_id, platform=None):
    sql = "SELECT * FROM project_links WHERE project_id=? AND disabled_at IS NULL"
    args = [project_id]
    if platform:
        sql += " AND platform=?"
        args.append(platform)
    return [dict(r) for r in db.query(sql + " ORDER BY id", tuple(args))]


def link(link_id):
    r = db.query("SELECT * FROM project_links WHERE id=?", (link_id,))
    if not r or r[0]["disabled_at"]:
        raise RuleViolation("找不到這個讀取範圍，或已經停用。")
    return dict(r[0])


def intake_rows(link_id):
    return [dict(r) for r in db.query("SELECT * FROM external_intake WHERE link_id=? ORDER BY id", (link_id,))]


confirmations.register("integration.real", label="允許實際連線外部平台", check=_real_check, execute=_real_exec,
                       done=lambda p, r: authorized(p["platform"]), idempotent=True,
                       alternatives=["先只用模擬測試", "先不連線"])
