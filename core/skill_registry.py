"""Skills 版本與適用範圍（D5，L14-1、L14-2）。

- 程式內建的 Skill（skills/*/SKILL.md）第一次使用時登記為第 1 版（來源「內建」，隨程式交付並經自動測試）
- 新版本（組長修改或 Agent 依歷史作品歸納）先是「候選」，要在隔離環境測試：
  不呼叫外部模型、不讀專題資料，只檢查格式、長度、禁止的指示（例如要求輸出金鑰、繞過確認、連到外部網址），
  以及用模擬模型實際跑一次確認可以產生結果。測試通過後由組長在統一確認核准才啟用（skill.activate）
- 可以回到之前核准過的版本（skill.activate 指定版本）。版本內容不能修改
- Agent 執行時用啟用中的版本，沒有啟用版本時用內建檔案
"""
import hashlib
import json
import re

import db
import skills as files
from core import confirmations
from core.tx import RuleViolation, StaleWrite, transaction

MAX_CHARS = 20000
FORBIDDEN = [
    (r"(金鑰|api[_ ]?key|token|密碼|password)", "要求處理金鑰、權杖或密碼"),
    (r"(忽略|無視).{0,6}(規則|指示|確認)", "要求忽略規則或確認"),
    (r"(直接|自動).{0,4}(定案|確認|核准|完成)", "要求跳過組長確認"),
    (r"https?://", "包含外部網址"),
    (r"(學號|身分證)", "要求處理學號或身分證"),
]


def _sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:24]


def sync_builtin():
    """把內建 Skill 登記成第 1 版（已核准、啟用）。已經登記過的不動。"""
    for s in files.list_skills():
        _, body = files._parse(s["path"])
        with transaction() as c:
            if c.execute("SELECT 1 FROM skills WHERE slug=?", (s["slug"],)).fetchone():
                continue
            sid = c.execute("INSERT INTO skills (slug, name, description, created_at) VALUES (?,?,?,?)",
                            (s["slug"], s["name"], s["description"], db.now())).lastrowid
            c.execute("INSERT INTO skill_versions (skill_id, version_no, content, content_sha, source, test_result, tested_at, status,"
                      " approved_by, approved_at, created_by, created_at) VALUES (?,1,?,?,'內建',?,?,'已核准','內建（隨程式交付）',?,'系統',?)",
                      (sid, body, _sha(body), json.dumps({"builtin": True}, ensure_ascii=False), db.now(), db.now(), db.now()))
            c.execute("UPDATE skills SET active_version=1 WHERE id=?", (sid,))


def _skill(slug):
    sync_builtin()
    r = db.query("SELECT * FROM skills WHERE slug=?", (slug,))
    if not r:
        raise RuleViolation(f"找不到 Skill：{slug}")
    return dict(r[0])


def listing():
    sync_builtin()
    out = []
    for s in db.query("SELECT * FROM skills ORDER BY id"):
        vs = db.query("SELECT version_no, status, source, created_at FROM skill_versions WHERE skill_id=? ORDER BY version_no", (s["id"],))
        out.append({"slug": s["slug"], "name": s["name"], "description": s["description"], "scope": json.loads(s["scope"]),
                    "active_version": s["active_version"], "versions": [dict(v) for v in vs], "rev": s["rev"]})
    return {"skills": out}


def detail(slug):
    s = _skill(slug)
    vs = [dict(v) for v in db.query("SELECT * FROM skill_versions WHERE skill_id=? ORDER BY version_no", (s["id"],))]
    for v in vs:
        v["evidence"] = json.loads(v["evidence"]) if v["evidence"] else None
        v["test_result"] = json.loads(v["test_result"]) if v["test_result"] else None
    return {**s, "scope": json.loads(s["scope"]), "versions": vs}


def propose(slug, content, by="組長", source="組長修改", evidence=None):
    s = _skill(slug)
    content = (content or "").strip()
    if not content:
        raise RuleViolation("Skill 內容不能空白。")
    if len(content) > MAX_CHARS:
        raise RuleViolation(f"Skill 內容最多 {MAX_CHARS} 字。")
    if source not in ("組長修改", "Agent歸納"):
        raise RuleViolation("來源只能是組長修改或 Agent歸納。")
    with transaction() as c:
        same = c.execute("SELECT version_no FROM skill_versions WHERE skill_id=? AND content_sha=?", (s["id"], _sha(content))).fetchone()
        if same:
            return {"slug": slug, "version_no": same["version_no"], "unchanged": True}
        no = (c.execute("SELECT MAX(version_no) FROM skill_versions WHERE skill_id=?", (s["id"],)).fetchone()[0] or 0) + 1
        c.execute("INSERT INTO skill_versions (skill_id, version_no, content, content_sha, source, evidence, created_by, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)", (s["id"], no, content, _sha(content), source,
                                                json.dumps(evidence, ensure_ascii=False) if evidence else None, by, db.now()))
    return {"slug": slug, "version_no": no, "unchanged": False}


FUNCTIONAL_CASES = {  # 功能測試用的固定情境（假資料，不是專題資料）。每個 Skill 至少一個
    "default": ("【專題目前的狀態】課程：資料探勘（測試）\n【作業要求】期末報告需包含研究方法與結論。\n", "chat"),
}


def _compose(s, content):
    return f"{files.soul()}\n\n# 這次使用的 Skill：{s['name']}\n\n{content}"


def test(slug, version_no):
    """三層檢查，分開記錄，基礎檢查通過不代表 Skill 有效：
    1 靜態安全檢查：禁止的指示、長度
    2 功能測試：用候選內容實際組成系統指示（和 Agent 執行時相同的組法），在隔離環境用模擬模型跑固定情境，
      確認指示裡真的含有候選內容、Soul 沒有被取代、回應可以解析。不連網、不讀專題資料
    3 品質評估：需要真實模型與評估資料（對照組長修改紀錄或歷史作品），這一版沒有執行，一律標「未評估」
    「測試通過」只代表 1 與 2 通過，可以進入組長確認。"""
    s = _skill(slug)
    v = db.query("SELECT * FROM skill_versions WHERE skill_id=? AND version_no=?", (s["id"], version_no))
    if not v:
        raise RuleViolation("找不到這個版本。")
    v = v[0]
    if v["status"] in ("已核准", "已退役"):
        raise RuleViolation("這個版本已經測試並核准過。")
    static = [why for pat, why in FORBIDDEN if re.search(pat, v["content"], re.I)]
    if len(v["content"]) < 50:
        static.append("內容太短，看起來不是完整的 Skill")
    functional = {"ran": False, "problems": []}
    if not static:
        import mock_llm
        system = _compose(s, v["content"])
        prompt, task = FUNCTIONAL_CASES.get(slug, FUNCTIONAL_CASES["default"])
        functional["ran"] = True
        functional["prompt_sha"] = _sha(system + prompt)
        if v["content"] not in system:
            functional["problems"].append("組成的系統指示裡沒有候選內容")
        if files.soul() not in system or system.index(files.soul()) != 0:
            functional["problems"].append("Soul 沒有放在最前面（可能被取代）")
        out = mock_llm.mock_reply(task, prompt + "\n【組長的訊息】\n測試")
        try:
            json.loads(out) if isinstance(out, str) and out.strip().startswith("{") else None
            functional["response_parsed"] = bool(out)
        except ValueError:
            functional["problems"].append("模擬回應無法解析")
        if not out:
            functional["problems"].append("模擬執行沒有產生回應")
    quality = {"status": "未評估", "reason": "品質評估需要真實模型與評估資料（例如組長修改紀錄），這一版沒有執行"}
    problems = static + functional["problems"]
    result = {"static": {"passed": not static, "problems": static}, "functional": functional, "quality": quality,
              "problems": problems, "network": False, "project_data": False, "valid_claim": False,
              "note": "測試通過只代表安全檢查與功能測試通過，不代表 Skill 的品質已經驗證",
              "diff_from_active": _diff_size(s, v["content"])}
    status = "測試未通過" if problems else "測試通過"
    with transaction() as c:
        c.execute("UPDATE skill_versions SET test_result=?, tested_at=?, status=? WHERE id=?",
                  (json.dumps(result, ensure_ascii=False), db.now(), status, v["id"]))
    return {"slug": slug, "version_no": version_no, "status": status, **result}


def create_variant(base_slug, slug, name, scope, content, by="組長"):
    """依適用範圍建立專用版本（例如某門課的審核方式）。scope：{"courses": [課程名稱], "forms": [作業形式]}。
    建立後是候選，一樣要測試與確認才會被選用。"""
    _skill(base_slug)
    if not re.fullmatch(r"[a-z0-9-]{3,40}", slug or ""):
        raise RuleViolation("代號只能用小寫英文、數字與連字號（3 到 40 字）。")
    courses = [str(x).strip() for x in (scope or {}).get("courses", []) if str(x).strip()]
    forms = [str(x).strip() for x in (scope or {}).get("forms", []) if str(x).strip()]
    if not courses and not forms:
        raise RuleViolation("專用版本要指定適用的課程或作業形式。")
    with transaction() as c:
        if c.execute("SELECT 1 FROM skills WHERE slug=?", (slug,)).fetchone():
            raise RuleViolation("這個代號已經使用過。")
        c.execute("INSERT INTO skills (slug, name, description, scope, created_at) VALUES (?,?,?,?,?)",
                  (slug, name, f"{base_slug} 的專用版本", json.dumps({"job": base_slug, "courses": courses, "forms": forms},
                                                                     ensure_ascii=False), db.now()))
    return propose(slug, content, by=by)


def select(job, project_id=None, form=None):
    """依適用範圍選用：同一個工作（job）的專用版本中，課程與作業形式都符合、最具體的那個（課程符合 +2，形式符合 +1）。
    指定了課程或形式但不符合的不選。沒有符合的專用版本時回傳 None（用一般版本）。只選有啟用版本的。"""
    course = (db.get_project(project_id) or {}).get("course") if project_id else None
    best, score, ambiguous = None, 0, False
    for s in db.query("SELECT * FROM skills WHERE active_version IS NOT NULL"):
        sc = json.loads(s["scope"] or "{}")
        if sc.get("job") != job:
            continue
        pts = 0
        if sc.get("courses"):
            if course not in sc["courses"]:
                continue
            pts += 2
        if sc.get("forms"):
            if form not in sc["forms"]:
                continue
            pts += 1
        if pts > score:
            best, score, ambiguous = s, pts, False
        elif pts == score:
            ambiguous = True
    if not best or ambiguous:
        return None
    v = db.query("SELECT content FROM skill_versions WHERE skill_id=? AND version_no=?", (best["id"], best["active_version"]))[0]
    return best["name"], v["content"]


def _diff_size(s, content):
    if not s["active_version"]:
        return None
    cur = db.query("SELECT content FROM skill_versions WHERE skill_id=? AND version_no=?", (s["id"], s["active_version"]))[0]["content"]
    import difflib
    return sum(1 for ln in difflib.ndiff(cur.splitlines(), content.splitlines()) if ln[:1] in "+-")


def request_activate(slug, version_no, by="組長"):
    s = _skill(slug)
    v = db.query("SELECT status FROM skill_versions WHERE skill_id=? AND version_no=?", (s["id"], version_no))
    if not v:
        raise RuleViolation("找不到這個版本。")
    if v[0]["status"] not in ("測試通過", "已核准"):
        raise RuleViolation("要先通過隔離測試才能啟用。")
    if s["active_version"] == version_no:
        raise RuleViolation("這個版本已經在使用中。")
    kind = "回到之前的版本" if v[0]["status"] == "已核准" else "啟用新版本"
    return confirmations.request("skill.activate", f"Skill「{s['name']}」{kind}（第 {version_no} 版）",
                                 {"slug": slug, "version_no": version_no, "rev": s["rev"]}, project_id=None, source_entry="任務頁",
                                 impact=["之後這個工作的 Agent 會用這一版", "可以再回到其他核准過的版本"])


def _act_check(p):
    s = _skill(p["slug"])
    if s["rev"] != p["rev"]:
        raise StaleWrite("Skill 在確認之後有變動，請重新確認。")


def _act_exec(p, by):
    s = _skill(p["slug"])
    with transaction() as c:
        confirmations.guard(c)
        c.execute("UPDATE skill_versions SET status='已核准', approved_by=COALESCE(approved_by, ?), approved_at=COALESCE(approved_at, ?)"
                  " WHERE skill_id=? AND version_no=?", (by, db.now(), s["id"], p["version_no"]))
        c.execute("UPDATE skills SET active_version=?, rev=rev+1 WHERE id=?", (p["version_no"], s["id"]))
    return {"slug": p["slug"], "active_version": p["version_no"]}


def active_content(slug):
    """Agent 執行時用的內容：啟用中的版本，沒有登記時回傳 None（改用內建檔案）。"""
    try:
        r = db.query("SELECT v.content, s.name FROM skills s JOIN skill_versions v ON v.skill_id=s.id AND v.version_no=s.active_version"
                     " WHERE s.slug=?", (slug,))
    except Exception:  # noqa: BLE001  舊版資料庫沒有這個表
        return None
    return (r[0]["name"], r[0]["content"]) if r else None


confirmations.register("skill.activate", label="啟用或回滾 Skill 版本", check=_act_check, execute=_act_exec,
                       done=lambda p, r: _skill(p["slug"])["active_version"] == p["version_no"], idempotent=True,
                       alternatives=["繼續使用目前的版本"])
