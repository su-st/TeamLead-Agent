"""學習平台（Moodle）唯讀匯入接到新核心（D6a）。

- 只讀組長加入專題讀取範圍的課程（project_links，平台 Moodle，目標是課程編號）
- 讀作業要求（說明與截止日）與公告（每篇的第一則），不讀繳交區裡任何人的檔案，不繳交、不發文
- 讀到的內容先列成候選，要組長在統一確認核准（moodle.import）才匯入專題文件。截止日只列出，不自動改專題的期限
- 同一個項目同一個版本（內容雜湊）只匯入一次，老師修改內容後是新版本，會再列為候選
- 實際登入要平台授權與實際連線授權都核准，而且 .env 設好學習平台網址與帳號。測試用假的用戶端（標示模擬）
"""
import hashlib
import json

import db
from core import confirmations, connectors
from core.tx import RuleViolation, StaleWrite, transaction



def _ver(*parts):
    return hashlib.sha256("\n".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:24]


def _client(fake):
    if fake is not None:
        return fake, True
    ok, why = connectors.can_send("Moodle")
    if not ok:
        raise RuleViolation(why)
    import moodle
    if not moodle.configured():
        raise RuleViolation(moodle.SETUP_HINT)
    return moodle.Moodle(), False


def fetch(link_id, fake=None, by="組長"):
    """讀取課程的作業要求與公告，列成候選並建立匯入確認。回傳 {candidates, confirmation_id}。"""
    lk = connectors.link(link_id)
    if lk["platform"] != "Moodle":
        raise RuleViolation("這個讀取範圍不是學習平台課程。")
    stage = lk["stage"] or db.get_project(lk["project_id"])["current_stage"]
    client, simulated = _client(fake)
    cid = int(lk["target"])
    cands = []
    try:
        if not simulated:
            client.__enter__()
        for it in client.items(cid):
            if it["type"] == "assign":
                a = client.assignment(it["cmid"])
                key = f"assign:{it['cmid']}"
                text = f"{it['name']}\n截止：{a.get('due') or '（沒有寫）'}\n\n{a.get('text') or ''}"
                cands.append({"key": key, "version": _ver(text), "title": it["name"], "kind": "作業要求", "text": text,
                              "due_date": a.get("due_date")})
            elif it["type"] == "forum":
                for post in client.news(it["cmid"]):
                    text = f"{post['title']}\n{post.get('date') or ''}\n\n{post.get('text') or ''}"
                    cands.append({"key": f"news:{post['d']}", "version": _ver(text), "title": "公告：" + post["title"], "kind": "其他",
                                  "text": text, "due_date": None})
    except ConnectionError as e:
        connectors.record("Moodle", "讀取", {"ok": False, "reason": str(e)}, simulated=simulated)
        raise RuleViolation(f"讀不到學習平台：{e}") from None
    finally:
        if not simulated:
            client.__exit__(None, None, None)
    done = {(r["item_key"], r["item_version"]) for r in db.query(
        "SELECT item_key, item_version FROM external_intake WHERE link_id=? AND state='已匯入'", (link_id,))}
    new = [c for c in cands if (c["key"], c["version"]) not in done]
    connectors.record("Moodle", "讀取", {"ok": True, "link_id": link_id, "items": len(cands), "new": len(new)}, simulated=simulated)
    if not new:
        return {"candidates": [], "confirmation_id": None, "simulated": simulated, "note": "沒有新的或更新過的內容"}
    conf = confirmations.request("moodle.import", f"匯入學習平台內容（{len(new)} 項）",
                                 {"link_id": link_id, "project_id": lk["project_id"], "stage": stage, "simulated": simulated,
                                  "items": new}, project_id=lk["project_id"], source_entry="任務頁",
                                 impact=[f"{c['kind']}：{c['title']}" + (f"（截止 {c['due_date']}）" if c["due_date"] else "")
                                         for c in new[:10]] + ["只匯入成專題文件，不會改專題期限，也不會繳交或發文"])
    return {"candidates": [{k: v for k, v in c.items() if k != "text"} for c in new], "confirmation_id": conf, "simulated": simulated}


def _check(p):
    if db.query("SELECT 1 FROM project_links WHERE id=? AND disabled_at IS NOT NULL", (p["link_id"],)):
        raise StaleWrite("這個課程的讀取範圍已經停用。")


def _exec(p, by):
    imported, skipped, dues = [], [], []
    with transaction() as c:
        confirmations.guard(c)
    for it in p["items"]:
        if db.query("SELECT 1 FROM external_intake WHERE link_id=? AND item_key=? AND item_version=? AND state='已匯入'",
                    (p["link_id"], it["key"], it["version"])):
            skipped.append(it["title"])
            continue
        did = db.add_document(p["project_id"], p["stage"], it["kind"], f"學習平台_{it['title'][:40]}.txt", it["text"].encode("utf-8"),
                              it["text"], source="學習平台", source_key=f"moodle:{it['key']}:{it['version']}")
        with transaction() as c:
            c.execute("INSERT OR IGNORE INTO external_intake (link_id, item_key, item_version, title, state, note, simulated, seen_at)"
                      " VALUES (?,?,?,?,'已匯入',?,?,?)", (p["link_id"], it["key"], it["version"], it["title"][:200],
                                                         json.dumps({"document_id": did}), int(p["simulated"]), db.now()))
        imported.append(it["title"])
        if it.get("due_date"):
            dues.append({"title": it["title"], "due_date": str(it["due_date"])})
    return {"imported": imported, "skipped": skipped, "due_dates": dues,
            "note": "截止日只列出，請確認後自己更新專題期限" if dues else None}


confirmations.register("moodle.import", label="匯入學習平台內容", check=_check, execute=_exec,
                       done=lambda p, r: all(db.query("SELECT 1 FROM external_intake WHERE link_id=? AND item_key=? AND item_version=?"
                                                      " AND state='已匯入'", (p["link_id"], i["key"], i["version"])) for i in p["items"]),
                       idempotent=True, alternatives=["先不匯入", "改成手動上傳"])
