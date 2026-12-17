"""文獻外部查證（D5，M4-13）：資料來源與授權評估、準備與隔離模擬。

三個問題分開判斷：
- 文獻是否存在（existence）
- 書目資訊是否正確（bibliographic）：作者、年份、標題和查到的紀錄是否相符
- 內容是否支持論點（support）：需要讀全文並對照論點，查書目的服務做不到，另外需要全文來源與授權

目前的做法：
- prepare()：只用程式整理「如果查詢，會送出什麼」（每一筆只有第一作者、年份、標題片段，不送內文），讓你評估
- simulate()：用內建假資料跑完整流程，紀錄標示模擬，三項一律「無法判定」（資料庫約束保證），不偽造結果
- 實際查詢（D6a 實作，待真實連線驗證）：要 Crossref 平台授權與實際連線授權（core/connectors）都核准才會連線
"""
import json
import re

import db
from core import doc_checks, integrations
from core.tx import RuleViolation, transaction

SOURCES = {"Crossref": {"existence": True, "bibliographic": True, "support": False,
                        "note": "只有書目資料，不能判斷內容是否支持論點"}}


def _title(entry):
    m = re.search(r"\(\d{4}[a-z]?\)\.?\s*(.+?)(?:\.|。)", entry) or re.search(r"[（(]\d{4}[)）]。?\s*(.+?)[。.]", entry)
    return (m.group(1).strip() if m else entry[:60]).strip()[:120]


def prepare(version_id):
    """整理每一筆參考文獻會送出的查詢內容（不送出）。"""
    text = doc_checks._text(version_id)
    _, entries = doc_checks.split_references(text)
    out = []
    for i, e in enumerate(entries, 1):
        author, year = doc_checks._entry_key(e)
        out.append({"seq": i, "entry": e[:200], "query": {"first_author": author, "year": year, "title": _title(e)}})
    return {"version_id": version_id, "entries": out, "would_send_to": "Crossref（尚未授權，沒有送出）",
            "not_sent": "報告內文、組員姓名、其他章節都不會送出", "sources": SOURCES}


def _record(c, version_id, seq, entry, source, simulated, evidence, by):
    c.execute("INSERT INTO literature_checks (version_id, entry_seq, entry_text, existence, bibliographic, support, source, simulated,"
              " evidence, checked_by, checked_at) VALUES (?,?,?,'無法判定','無法判定','無法判定',?,?,?,?,?)",
              (version_id, seq, entry[:500], source, int(simulated), json.dumps(evidence, ensure_ascii=False), by, db.now()))


def simulate(version_id, by="組長"):
    """隔離模擬：用假資料走完流程，結果一律無法判定並標示模擬。"""
    p = prepare(version_id)
    if not p["entries"]:
        raise RuleViolation("這個版本找不到參考文獻清單。")
    fixture = integrations.simulate("Crossref", by=by)["result"]
    with transaction() as c:
        for e in p["entries"]:
            _record(c, version_id, e["seq"], e["entry"], "模擬", True,
                    {"would_send": e["query"], "fixture_hits": len(fixture["items"]), "note": "模擬資料，不代表文獻真的存在或不存在"}, by)
    return {**p, "simulated": True, "results": checks(version_id)["checks"][-len(p["entries"]):]}


def verify(version_id, by="組長", fake=None):
    """實際查證（D6a）。
    - 沒有平台授權與實際連線授權、也沒有給假傳輸：每筆記「未查詢」，三項無法判定
    - 給假傳輸（隔離模擬）：照樣比對，但資料庫一律記「模擬」與無法判定，程式的判斷另外放在回應的 simulated_judgment，
      不寫成查證結果
    - 兩層授權都核准：連線 Crossref，存在與書目依比對結果記錄，內容支持一律無法判定
    查詢失敗的條目記「未查詢」並寫原因，不猜。"""
    from core import connectors, crossref
    p = prepare(version_id)
    if not p["entries"]:
        raise RuleViolation("這個版本找不到參考文獻清單。")
    ok, why = connectors.can_send("Crossref")
    if fake is None and not ok:
        with transaction() as c:
            for e in p["entries"]:
                _record(c, version_id, e["seq"], e["entry"], "未查詢", False, {"reason": why}, by)
        return {**p, "status": "未查詢", "reason": why + "。三項都是無法判定"}
    t = connectors.transport("Crossref", fake)
    results = []
    for e in p["entries"]:
        try:
            j = crossref.judge(e["query"], crossref.lookup(e["query"], t))
            err = None
        except (ConnectionError, ValueError) as ex:
            j, err = crossref.judge(e["query"], None), str(ex)
        results.append({"seq": e["seq"], "judgment": j, "error": err})
    with transaction() as c:
        for e, r in zip(p["entries"], results):
            j = r["judgment"]
            if t.simulated:
                _record(c, version_id, e["seq"], e["entry"], "模擬", True,
                        {"sent": crossref.query_params(e["query"]), "simulated_judgment": j, "note": "模擬資料，不是查證結果"}, by)
            elif r["error"]:
                _record(c, version_id, e["seq"], e["entry"], "未查詢", False, {"reason": r["error"]}, by)
            else:
                c.execute("INSERT INTO literature_checks (version_id, entry_seq, entry_text, existence, bibliographic, support, source,"
                          " simulated, evidence, checked_by, checked_at) VALUES (?,?,?,?,?,?,?,0,?,?,?)",
                          (version_id, e["seq"], e["entry"][:500], j["existence"], j["bibliographic"], "無法判定", "Crossref",
                           json.dumps({"sent": crossref.query_params(e["query"]), **j}, ensure_ascii=False), by, db.now()))
        integrations._event(c, "Crossref", "查證", {"version_id": version_id, "entries": len(results),
                                                  "errors": sum(1 for r in results if r["error"])}, simulated=t.simulated, by=by)
    out = {**p, "status": "模擬" if t.simulated else "已查詢", "results": checks(version_id)["checks"][-len(results):]}
    if t.simulated:
        out["simulated_judgment"] = [{"seq": r["seq"], **r["judgment"]} for r in results]
        out["note"] = "隔離模擬：判斷只用來檢查比對規則，沒有寫成查證結果"
    return out


def checks(version_id):
    rows = [dict(r) for r in db.query("SELECT * FROM literature_checks WHERE version_id=? ORDER BY id", (version_id,))]
    for r in rows:
        r["evidence"] = json.loads(r["evidence"]) if r["evidence"] else None
    return {"version_id": version_id, "checks": rows,
            "summary": "外部查證尚未授權，存在、書目、內容支持都是無法判定" if all(r["existence"] == "無法判定" for r in rows) else None}
