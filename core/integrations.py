"""外部平台（D5，M13、L13）：技術審查、授權機制與隔離模擬測試。

這一版的範圍（依 12/14 指示）：
- 每個平台都有技術審查（會呼叫哪裡、送出什麼、讀回什麼、要不要帳號、費用、權限、風險），寫在 REVIEW，畫面可以直接顯示
- 授權狀態：未授權 → 模擬 → 已授權 → 已撤銷。「已授權」要組長在統一確認核准（integration.authorize），
  而且組長要先表示已經自己設定好帳號或權杖（credential_state）。程式不讀取、不顯示、不儲存任何權杖或密碼
- 模擬測試只用程式內建的假資料（FIXTURES），不連網、不送出任何實際資料，紀錄標示模擬
- 實際呼叫外部服務：這一版沒有實作。即使授權了，real_call() 也會拒絕並說明，等你另外明確授權實際傳送後才接上
  （需要帳號、權杖、費用、對外開放本機服務或實際傳送資料時，另行取得你的授權）
"""
import json

import db
from core import confirmations
from core.tx import RuleViolation, StaleWrite, transaction

REVIEW = {
    "LINE": {"purpose": "預警、提醒、週摘要推送到組長本人的 LINE", "direction": "送出",
             "endpoint": "LINE Messaging API（api.line.me）push message", "data_sent": "通知標題與說明（去識別後），只送給組長本人",
             "data_read": "無", "account": "需要 LINE Developers 的 Messaging API channel 與 channel access token",
             "cost": "免費方案每月有則數上限，超過需付費（不會自動升級）", "permission": "只推送給組長本人",
             "risks": ["權杖外洩可以冒用 channel 發訊息", "通知內容會經過 LINE 伺服器"], "local_exposure": "不需要（只送出，不接收 webhook）"},
    "GitHub": {"purpose": "唯讀讀取提交與 PR，掌握實際進度與自動送審", "direction": "讀取",
               "endpoint": "GitHub REST API（api.github.com）repos/commits、pulls", "data_sent": "查詢參數（儲存庫名稱）",
               "data_read": "提交訊息、作者帳號、PR 標題與變更檔案清單", "account": "需要唯讀的 fine-grained personal access token",
               "cost": "免費", "permission": "只要 contents:read、pull_requests:read", "risks": ["組員帳號屬於個人資料，要經過組員同意"],
               "local_exposure": "不需要（輪詢，不開 webhook）"},
    "OneDrive": {"purpose": "讀取同步到本機的共用資料夾（已有的資料夾收件）", "direction": "讀取本機",
                 "endpoint": "本機的 OneDrive 同步資料夾（不呼叫雲端 API）", "data_sent": "無", "data_read": "組長指定資料夾裡的檔案",
                 "account": "不需要（使用電腦已經登入的 OneDrive）", "cost": "免費", "permission": "只讀指定資料夾",
                 "risks": ["同步資料夾裡可能有不相關的檔案，只讀指定的子資料夾"], "local_exposure": "不需要"},
    "Graph": {"purpose": "唯讀讀取共編文件的版本與修改者", "direction": "讀取",
              "endpoint": "Microsoft Graph（graph.microsoft.com）drive items、versions", "data_sent": "查詢參數",
              "data_read": "檔案版本、修改時間、修改者", "account": "需要在 Azure 註冊應用程式並由組長登入授權（OAuth）",
              "cost": "免費（學校帳號可能需要學校管理員同意應用程式）", "permission": "Files.Read",
              "risks": ["學校租用戶可能不允許自行註冊應用程式", "需要在本機接收 OAuth 回呼"], "local_exposure": "OAuth 回呼要開本機連接埠（只限 127.0.0.1）"},
    "Canva": {"purpose": "把簡報匯出成檔案納入審核", "direction": "讀取",
              "endpoint": "Canva Connect API 的 export", "data_sent": "設計編號", "data_read": "匯出的 PDF 或 PPTX",
              "account": "需要 Canva 開發者應用程式與 OAuth", "cost": "部分功能需要付費方案", "permission": "design:content:read",
              "risks": ["需要對外的 OAuth 回呼網址", "可能產生費用"], "local_exposure": "需要（OAuth 回呼），要另外評估"},
    "Moodle": {"purpose": "唯讀匯入課程公告、作業與繳交區", "direction": "讀取",
               "endpoint": "學校 Moodle 網站（舊版已有唯讀匯入）", "data_sent": "登入資訊（由你在本機設定）",
               "data_read": "本人儀表板、課程名稱、教師、作業名稱、說明、截止日、附件名稱與公告首文", "account": "獨立測試站由本人在本機輸入，其他模式依啟動器設定",
               "cost": "免費", "permission": "唯讀，不繳交、不發文、不讀同學內容", "risks": ["帳號密碼要妥善保存"], "local_exposure": "不需要"},
    "Crossref": {"purpose": "文獻查證：確認文獻存在、書目資訊是否正確", "direction": "送出查詢",
                 "endpoint": "Crossref REST API（api.crossref.org）works 查詢", "data_sent": "參考文獻條目的作者、年份、標題（不送內文）",
                 "data_read": "符合的文獻書目資料（DOI、標題、作者、年份、期刊）",
                 "account": "不需要帳號（建議在 User-Agent 附聯絡信箱，屬於你的個人資料，要你同意）", "cost": "免費",
                 "permission": "只查詢書目", "risks": ["參考文獻標題會送到外部服務", "判斷「內容是否支持論點」無法只靠書目，需要全文與另外授權"],
                 "local_exposure": "不需要"},
}

# 模擬用的假資料（不連網）。每個平台回傳的格式和實際 API 的重點欄位相同
FIXTURES = {
    "LINE": {"sent": 1, "to": "組長本人（模擬）"},
    "GitHub": {"commits": [{"sha": "abc1234", "message": "完成研究方法初稿", "author": "組員A（模擬）"}], "pulls": []},
    "OneDrive": {"files": [{"name": "模擬_研究方法.docx", "modified": "2026-12-10"}]},
    "Graph": {"versions": [{"id": "1.0", "modified_by": "組員A（模擬）"}]},
    "Canva": {"export": {"format": "pptx", "pages": 12}},
    "Moodle": {"assignments": [{"name": "模擬期末報告", "due": "2027-01-10"}]},
    "Crossref": {"items": [{"DOI": "10.0000/simulated", "title": ["Simulated title"], "author": [{"family": "Smith"}], "issued": {"date-parts": [[2020]]}}]},
}


def _ensure(platform):
    if platform not in REVIEW:
        raise RuleViolation(f"沒有這個平台：{platform}（可以用：{'、'.join(REVIEW)}）")
    with transaction() as c:
        if not c.execute("SELECT 1 FROM integrations WHERE platform=?", (platform,)).fetchone():
            c.execute("INSERT INTO integrations (platform, review) VALUES (?,?)", (platform, json.dumps(REVIEW[platform], ensure_ascii=False)))


def _event(c, platform, kind, detail, simulated=True, by="組長"):
    c.execute("INSERT INTO integration_events (platform, kind, detail, simulated, created_by, created_at) VALUES (?,?,?,?,?,?)",
              (platform, kind, json.dumps(detail, ensure_ascii=False) if not isinstance(detail, str) else detail, int(simulated), by, db.now()))


def get(platform):
    _ensure(platform)
    r = dict(db.query("SELECT * FROM integrations WHERE platform=?", (platform,))[0])
    r["review"] = json.loads(r["review"])
    r["scopes"] = json.loads(r["scopes"])
    r["events"] = [dict(e) for e in db.query("SELECT kind, detail, simulated, created_by, created_at FROM integration_events WHERE platform=?"
                                             " ORDER BY id DESC LIMIT 20", (platform,))]
    r["real_calls"] = "這一版沒有實作實際呼叫，需要你另外明確授權實際傳送後才接上"
    return r


def all_platforms():
    return {"platforms": [{k: v for k, v in get(p).items() if k != "events"} for p in REVIEW],
            "note": "程式不讀取、不顯示、不儲存任何權杖或密碼。帳號與權杖請自己設定，這裡只記錄你表示已經設定。"}


def mode(platform):
    r = db.query("SELECT mode FROM integrations WHERE platform=?", (platform,))
    return r[0]["mode"] if r else "未授權"


def declare_credential(platform, configured, hint=None, by="組長"):
    """組長表示已經自己設定好帳號或權杖（程式不檢查內容、不讀取值）。hint 只能是設定位置的說明，不能是權杖本身。"""
    _ensure(platform)
    hint = (hint or "").strip()[:80] or None
    if hint and (len(hint) > 40 and " " not in hint):
        raise RuleViolation("說明看起來像權杖本身，請只寫設定的位置（例如 .env 的 LINE_TOKEN），不要貼上權杖。")
    with transaction() as c:
        c.execute("UPDATE integrations SET credential_state=?, credential_hint=?, rev=rev+1 WHERE platform=?",
                  ("已設定" if configured else "未設定", hint, platform))
        _event(c, platform, "設定狀態", {"configured": bool(configured)}, simulated=False, by=by)
    return get(platform)


def simulate(platform, by="組長"):
    """隔離模擬測試：只用內建假資料，不連網、不送出資料。未授權也可以執行。"""
    _ensure(platform)
    data = FIXTURES[platform]
    with transaction() as c:
        if mode(platform) == "未授權":
            c.execute("UPDATE integrations SET mode='模擬', rev=rev+1 WHERE platform=?", (platform,))
        c.execute("UPDATE integrations SET last_check_at=?, last_check_result=? WHERE platform=?", (db.now(), "模擬成功", platform))
        _event(c, platform, "模擬測試", {"fixture_keys": sorted(data)}, simulated=True, by=by)
    return {"platform": platform, "simulated": True, "network": False, "data_sent": None, "result": data,
            "note": "模擬資料，沒有連網，也沒有送出任何資料。"}


def request_authorize(platform, scopes, by="組長"):
    _ensure(platform)
    r = get(platform)
    if r["credential_state"] != "已設定":
        raise RuleViolation("請先自己設定好帳號或權杖，再在這裡表示已設定（程式不會讀取或保存權杖）。")
    if r["mode"] == "已授權":
        raise RuleViolation("這個平台已經授權。")
    if not scopes:
        raise RuleViolation("請選擇要授權的範圍。")
    import os
    if os.getenv("TEAMLEAD_UAT")=="Ollama":
        from core.station_tools import SCOPES
        if platform in SCOPES and list(scopes)!=[SCOPES[platform]]:
            raise RuleViolation("請使用此測試站的限定唯讀範圍。")
    rv = REVIEW[platform]
    return confirmations.request("integration.authorize", f"授權外部平台 {platform}（{'、'.join(scopes)}）",
                                 {"platform": platform, "scopes": list(scopes), "rev": r["rev"]}, project_id=None, source_entry="任務頁",
                                 impact=[f"送出：{rv['data_sent']}", f"讀取：{rv['data_read']}", f"費用：{rv['cost']}",
                                         f"本機對外：{rv['local_exposure']}", "本步只記錄平台授權，另需實際連線授權及個別操作"])


def _auth_check(p):
    r = db.query("SELECT rev, credential_state FROM integrations WHERE platform=?", (p["platform"],))[0]
    if r["rev"] != p["rev"] or r["credential_state"] != "已設定":
        raise StaleWrite("平台設定在確認之後有變動，請重新授權。")


def _auth_exec(p, by):
    with transaction() as c:
        confirmations.guard(c)
        c.execute("UPDATE integrations SET mode='已授權', scopes=?, authorized_by=?, authorized_at=?, revoked_at=NULL, rev=rev+1 WHERE platform=?",
                  (json.dumps(p["scopes"], ensure_ascii=False), by, db.now(), p["platform"]))
        _event(c, p["platform"], "授權", {"scopes": p["scopes"]}, simulated=False, by=by)
    return {"platform": p["platform"], "mode": "已授權"}


def revoke(platform, by="組長"):
    _ensure(platform)
    with transaction() as c:
        c.execute("UPDATE integrations SET mode='已撤銷', revoked_at=?, rev=rev+1 WHERE platform=?", (db.now(), platform))
        import os
        if os.getenv("TEAMLEAD_UAT") and platform in ("Moodle","Crossref"):
            c.execute("UPDATE permissions SET revoked_at=?, revoked_by=? WHERE scope=? AND revoked_at IS NULL",
                      (db.now(),by,"real:"+platform))
        _event(c, platform, "撤銷", {}, simulated=False, by=by)
    return get(platform)


def real_call(platform, action, payload=None):
    """實際呼叫外部服務。這一版一律拒絕（不連網、不送出資料），並留下紀錄。"""
    _ensure(platform)
    with transaction() as c:
        _event(c, platform, "拒絕", {"action": action, "reason": "實際呼叫尚未授權實作"}, simulated=False, by="系統")
    if mode(platform) != "已授權":
        raise RuleViolation(f"{platform} 還沒有授權，不會連線。")
    raise RuleViolation(f"{platform} 的實際呼叫這一版沒有實作。要接上實際傳送，需要你另外明確授權（帳號、資料傳送與可能的費用）。")


confirmations.register("integration.authorize", label="授權外部平台", check=_auth_check, execute=_auth_exec,
                       done=lambda p, r: mode(p["platform"]) == "已授權", idempotent=True,
                       alternatives=["先只用模擬測試", "先不使用這個平台"])
