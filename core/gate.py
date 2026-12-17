"""模型呼叫安全閘道（D1 改版）：所有模型呼叫一律經過這裡，包括舊版 Streamlit 流程與新版流程。

外傳前依序檢查，任何一項不通過就拒絕，並在 model_calls 留下紀錄（不記錄內容）：
1. 模擬模式（LLM_MOCK、展示模式）不送任何東西出去，只做去識別與紀錄
2. 「model:external」授權
3. 服務方案聲明（免費、付費）。沒有聲明或未知就停止，因為不知道資料怎麼被使用、會不會產生費用
4. 費用：付費方案需要「cost:model」授權，額外費用預設為 0
5. 資料來源（見 core/provenance.py）：呼叫端宣告的來源、同一流程前面模型輸出的來源，
   再加上內容比對（全部專題、過去模型輸出的指紋）找到的來源，全部展開到原始資料後逐一檢查。
   有宣告時，比對到卻沒宣告的來源直接拒絕。沒有指定專題或屬於別的專題的資料（沒有跨專題授權）一律拒絕。
   老師的課程資料可以送出。其他文件與成果需要組長對那一份的授權（send:document），
   組員的成果與小組共同資料還需要相關組員對「目前服務方案揭露內容」的同意。名單一律不送
6. 去識別：成員姓名、名字、別名換成每次不同的標記，學號、電子郵件、手機遮蔽。
   送出前再檢查一次已知識別資料是否還在，還在就拒絕。去識別不能保證移除所有可辨識資訊
7. 回覆只把這次的標記換回真名。原文本來就寫的「組員A」之類文字不會被換成任何人

llm.generate 也會檢查呼叫是否來自閘道，繞過閘道直接呼叫會被拒絕。
"""
import contextlib
import json
import os
import re
import secrets
import threading

import db
import llm
from core import permissions, provenance
from core.tx import RuleViolation

PROFILE_KEY = "model_service_profile"
TIERS = ("免費", "付費")
DISCLOSURE = {
    "免費": ("GEMINI-FREE-202612",
             "成果會送到 Google Gemini API 免費方案審核或整理。依 Google 條款，免費方案送出的內容與回應可能被用於提供、改進與開發產品，"
             "並可能由人工審閱者閱讀。送出前會遮蔽姓名、學號等識別資料，但去識別不能保證完全移除可辨識資訊。可以隨時撤回，撤回不影響已送出的內容。"),
    "付費": ("GEMINI-PAID-202612",
             "成果會送到 Google Gemini API 付費方案審核或整理。依 Google 條款，付費方案不使用送出的內容改進產品，但內容仍會傳到 Google 處理。"
             "送出前會遮蔽姓名、學號等識別資料，但去識別不能保證完全移除可辨識資訊。可以隨時撤回，撤回不影響已送出的內容。"),
}
COURSE_TYPES = {"作業要求", "評分標準", "範本", "老師回饋"}
GROUP_TYPES = {"討論資料", "成果文件"}
NEVER_TYPES = {"名單"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<!\d)09\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)")

_ctx = threading.local()


class GateRefused(permissions.PermissionDenied, llm.LLMError):
    """閘道在外傳前拒絕。內容沒有送出。舊版畫面用 LLMError 顯示錯誤，所以兩種都算。"""


def is_mock():
    from core import netguard
    return netguard.isolated()  # D6c：和評估分類、外部傳輸用同一個判斷


def via_gate():
    return getattr(_ctx, "ok", False)


@contextlib.contextmanager
def _sending(project_id, purpose, prepared):
    from core import model_budget
    _ctx.budget = (project_id, purpose, None)
    if not is_mock() and project_id:
        revision = model_budget.status(project_id)["rev"]
        _ctx.budget = (project_id, purpose, revision)
    _ctx.prepared = prepared
    _ctx.ok = True
    try:
        yield
    finally:
        _ctx.ok = False
        _ctx.budget = None
        _ctx.prepared = None


# ---------- 服務方案與同意 ----------
def profile():
    raw = db.get_meta(PROFILE_KEY)
    try:
        p = json.loads(raw) if raw else None
    except ValueError:
        p = None
    return p if p and p.get("tier") in TIERS else None


def _disclosure(tier):
    import os
    if os.getenv("TEAMLEAD_UAT")=="Ollama" and tier=="免費" and (profile() or {}).get("provider")=="Ollama":
        return ("OLLAMA-LOCAL-UAT-1","僅供本機 Ollama 合成測試。使用去識別的虛構資料，禁止轉送雲端。撤回阻止後續呼叫，不影響已送出內容。")
    return DISCLOSURE[tier]


def declare_profile(tier, by="組長", provider="Gemini", note=""):
    if tier not in TIERS:
        raise RuleViolation(f"服務方案只能是：{'、'.join(TIERS)}")
    db.set_meta(PROFILE_KEY, json.dumps({"provider": provider, "tier": tier, "declared_by": by, "declared_at": db.now(),
                                         "source": "使用者聲明", "note": note}, ensure_ascii=False))
    db.log(None, by, "聲明模型服務方案", result=f"{provider} {tier}")


# 組員對「傳送外部模型」的決定（D4 統一語意）：
# - 同意：針對目前服務方案的資料使用說明同意。要先聲明方案
# - 拒絕：沒有同意（第一次就拒絕，或撤回後再表示拒絕）。資料庫第 1 版的約束用「不同意」，API 與畫面一律用「拒絕」，只在這裡轉換
# - 撤回：收回之前有效的同意。只有目前是同意時才能撤回
# 拒絕與撤回是不同的決定：目前是同意時要停止，用撤回（不能用拒絕），沒有同意過不能撤回（要用拒絕）。
# 狀態沒有改變的決定（例如已經拒絕又拒絕一次）不新增紀錄，回傳 unchanged。
CONSENT_DECISIONS = ("同意", "拒絕", "撤回")
_TO_DB = {"同意": "同意", "拒絕": "不同意", "撤回": "撤回"}
_FROM_DB = {"同意": "同意", "不同意": "拒絕", "撤回": "撤回"}


def consent_state(member_id, conn=None):
    """目前的狀態：未表示、同意、拒絕、撤回（API 用語）。另外回傳最後一筆的揭露內容。"""
    sql = ("SELECT decision, evidence, recorded_at FROM member_consents WHERE member_id=? AND scope='傳送外部模型'"
           " ORDER BY id DESC LIMIT 1")
    rows = conn.execute(sql, (member_id,)).fetchall() if conn is not None else db.query(sql, (member_id,))
    if not rows:
        return {"state": "未表示", "evidence": None, "recorded_at": None}
    return {"state": _FROM_DB.get(rows[0]["decision"], rows[0]["decision"]), "evidence": rows[0]["evidence"],
            "recorded_at": rows[0]["recorded_at"]}


def allowed_consent_decisions(state):
    return {"未表示": ["同意", "拒絕"], "同意": ["撤回", "同意"], "拒絕": ["同意"], "撤回": ["同意", "拒絕"]}.get(state, ["同意", "拒絕"])


def record_external_consent(member_id, decision, method, by="組長", tier=None):
    """記錄組員對傳送外部模型的決定。讀取目前狀態與寫入在同一個交易，兩個畫面同時送出不會產生矛盾的紀錄。
    回傳 {state, previous, unchanged}。"""
    from core.tx import transaction
    tier = tier or (profile() or {}).get("tier")
    if decision not in CONSENT_DECISIONS:
        raise RuleViolation("組員的決定只能是同意、拒絕或撤回。")
    if decision == "同意" and tier not in TIERS:
        raise RuleViolation("請先聲明模型服務方案，同意必須針對該方案的資料使用說明。")
    if not (method or "").strip():
        raise RuleViolation("請寫下取得方式（例如群組訊息、口頭、書面）。")
    did, text = _disclosure(tier) if tier in TIERS else ("", "")
    with transaction() as c:
        cur = consent_state(member_id, conn=c)
        prev = cur["state"]
        if decision == "撤回" and prev != "同意":
            raise RuleViolation("目前沒有有效的同意，不能撤回。組員沒有同意過要記錄不同意時，請用「拒絕」。")
        if decision == "拒絕" and prev == "同意":
            raise RuleViolation("組員目前是同意狀態，要停止使用請記錄「撤回」，不是拒絕。")
        same_disclosure = decision == "同意" and did and did in (cur["evidence"] or "")
        if (decision == prev and decision != "同意") or (prev == "同意" and same_disclosure):
            return {"state": prev, "previous": prev, "unchanged": True}
        evidence = (f"揭露版本 {did}：{text}" if decision == "同意" else
                    "拒絕傳送外部模型" if decision == "拒絕" else "撤回先前的同意")
        c.execute("INSERT INTO member_consents (member_id, scope, decision, method, evidence, effective_at, recorded_by, recorded_at)"
                  " VALUES (?,'傳送外部模型',?,?,?,?,?,?)", (member_id, _TO_DB[decision], method.strip(), evidence, db.now(), by, db.now()))
    return {"state": decision, "previous": prev, "unchanged": False}


def consent_ok(member_id, tier=None):
    tier = tier or (profile() or {}).get("tier")
    if tier not in TIERS:
        return False
    rows = db.query("SELECT decision, evidence FROM member_consents WHERE member_id=? AND scope='傳送外部模型' ORDER BY id DESC LIMIT 1",
                    (member_id,))
    return bool(rows) and rows[0]["decision"] == "同意" and _disclosure(tier)[0] in (rows[0]["evidence"] or "")


def authorize_content(kind, item_id, by="組長", note=""):
    """組長授權某一份文件或成果可以在去識別後送外部模型。kind：document、submission、version。"""
    permissions.grant("send:content", by=by, resource=f"{kind}:{item_id}", note=note)


# ---------- 去識別 ----------
def _aliases(name):
    out = [name]
    if len(name) == 3:
        out.append(name[1:])
    elif len(name) == 4:
        out.append(name[2:])
    return out


def people(project_id):
    """這個專題所有成員（含組長與已移出的人）的姓名與可能的稱呼。"""
    if not project_id:
        return []
    rows = db.query("SELECT name FROM members WHERE project_id=?", (project_id,))
    names = []
    for r in rows:
        if r["name"]:
            names += _aliases(r["name"].strip())
    return list(dict.fromkeys(n for n in names if len(n) >= 2))


def redact(text, names):
    """回傳 (去識別後文字, 標記→原文)。標記每次呼叫不同，原文不會剛好出現同樣的標記。"""
    text = text or ""
    nonce = secrets.token_hex(2)
    while nonce in text:
        nonce = secrets.token_hex(2)
    mapping, out = {}, text
    for i, n in enumerate(sorted(dict.fromkeys(names), key=len, reverse=True), 1):
        if n and n in out:
            token = f"⟦P{i}-{nonce}⟧"
            out = out.replace(n, token)
            mapping[token] = n
    out = llm.mask_ids(out)
    out = EMAIL.sub("＜電子郵件＞", out)
    out = PHONE.sub("＜電話＞", out)
    return out, mapping


def restore(obj, mapping):
    if isinstance(obj, str):
        for token, name in mapping.items():
            obj = obj.replace(token, name)
        return obj
    if isinstance(obj, list):
        return [restore(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: restore(v, mapping) for k, v in obj.items()}
    return obj


def leaks(text, names):
    """去識別後仍然看得到的已知識別資料。"""
    found = [n for n in names if n and n in text]
    if llm.STUDENT_ID.search(text):
        found.append("學號")
    if EMAIL.search(text) or PHONE.search(text):
        found.append("聯絡資料")
    return found


# ---------- 資料來源與授權 ----------
def _describe(ref):
    """原始來源的名稱、類型與相關組員。"""
    kind, item_id = provenance.parse(ref)
    if kind == "document":
        d = db.query("SELECT filename, doc_type FROM documents WHERE id=?", (item_id,))[0]
        return {"kind": kind, "id": item_id, "label": d["filename"], "types": set(db.doc_types(d))}
    if kind == "submission":
        s = db.query("SELECT project_id, filename, author FROM submissions WHERE id=?", (item_id,))[0]
        names = {r["name"]: r["id"] for r in db.query("SELECT id, name FROM members WHERE project_id=?", (s["project_id"],))}
        who = [names[n] for n in db.split_refs(s["author"] or "") if n in names]
        return {"kind": kind, "id": item_id, "label": s["filename"], "types": {"成果"}, "members": who}
    if kind == "upload":  # 組長上傳的附件：作者不明，當成小組共同內容（要授權與全體組員同意）
        u = db.query("SELECT original_name FROM uploads WHERE id=?", (item_id,))[0]
        return {"kind": kind, "id": item_id, "label": f"附件 {u['original_name']}", "types": {"附件"}, "members": None}
    v = db.query("SELECT d.name, d.owner_member_id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                 " WHERE v.id=?", (item_id,))[0]
    return {"kind": kind, "id": item_id, "label": v["name"], "types": {"成果"},
            "members": [v["owner_member_id"]] if v["owner_member_id"] else None}


def sources(project_id, prompt):
    """D1 相容：內容比對找到的原始來源（現在比對全部專題與過去模型輸出）。"""
    found = _detected(prompt)
    return [_describe(r) for r in found]


def _detected(prompt, *, matches=None):
    det = matches if matches is not None else provenance.detect(prompt)
    found = dict(det["direct"])
    for cid in det["calls"]:
        found.update(provenance.resolve([f"call:{cid}"]))
    return found


def _local_sources(pid, full, detected, resolved, matches):
    """Discount only incidental preview hits fully explained by declared local text.
    Never relax explicit/flow sources, another project, or external dispatch.
    """
    pending={ref for ref,owner in detected.items()
             if owner is None and ref.startswith("upload:") and ref not in resolved}
    if not pending:
        return detected
    index=provenance.prompt_index(full)
    covered=set()
    for ref,owner in resolved.items():
        if owner!=pid:
            continue
        kind,uid=provenance.parse(ref)
        if kind=="upload":
            rows=db.query("SELECT text FROM uploads WHERE id=? AND project_id IS ? "
                          "AND removed_at IS NULL AND text_status='已擷取'",(uid,pid))
        elif kind=="document" and pid is not None:
            rows=db.query("SELECT text FROM documents WHERE id=? AND project_id=?",(uid,pid))
        else:
            continue
        for row in rows:
            covered.update(index.intersection(provenance.prompt_index(row["text"])))
    if not covered:
        return detected

    # A previous intake output may quote a template, causing detect() to also
    # infer every attachment of that call. Keep any non-verbatim lineage.
    protected=set()
    quoted=set()
    for cid in matches["calls"]:
        call=db.query("SELECT purpose,output_fingerprint,resolved_sources FROM model_calls WHERE id=?",(cid,))[0]
        refs=pending.intersection(json.loads(call["resolved_sources"] or "[]"))
        if not refs:
            continue
        hits=index.intersection(json.loads(call["output_fingerprint"] or "[]"))
        if call["purpose"]=="建案文字分析" and hits and hits<=covered:
            quoted.update(refs)
        else:
            protected.update(refs)
    result=detected.copy()
    for ref in pending-protected:
        rows=db.query("SELECT text FROM uploads WHERE id=? AND project_id IS NULL AND purpose='專題預覽' "
                      "AND removed_at IS NULL AND text_status='已擷取'",(provenance.parse(ref)[1],))
        if rows:
            # Check every window, not just the sampled fingerprint. One
            # unexplained fragment is enough to retain the original rejection.
            hits=index.intersection(provenance.prompt_index(rows[0]["text"]))
            if (hits or ref in quoted) and hits<=covered:
                result.pop(ref)
    return result


def _all_members(project_id):
    return [r["id"] for r in db.query("SELECT id FROM members WHERE project_id=? AND removed_at IS NULL AND role<>'組長'",
                                      (project_id,))]


def _task_members(version_id):
    rows = db.query("SELECT DISTINCT a.member_id FROM deliverable_versions v JOIN deliverable_tasks dt ON dt.deliverable_id=v.deliverable_id"
                    " JOIN task_assignees a ON a.task_id=dt.task_id AND a.removed_at IS NULL WHERE v.id=?", (version_id,))
    return [r["member_id"] for r in rows]


def cross_project_allowed(src_pid, dst_pid):
    """跨專題只接受針對這兩個專題、這個方向的明確授權，「全部」授權不算。"""
    return permissions.allowed("share:cross_project", f"project:{src_pid}>project:{dst_pid}")


def check(project_id, prompt, tier, declared=None):
    """外傳前的資料來源與授權檢查。回傳 (可以送出, 原因清單, 原始來源 {來源: 專題})。

    declared 是呼叫端宣告的來源清單（新核心一定要給）。None 代表舊版流程沒有宣告，
    這時以內容比對找到的來源為準，再加上同一流程裡前面模型輸出的來源。
    有宣告時，內容比對找到但沒有宣告的來源一律拒絕（宣告不完整）。"""
    problems = []
    refs = set(provenance.flow_refs()) | set(declared or [])
    try:
        resolved = provenance.resolve(sorted(refs))
    except provenance.SourceError as e:
        return False, [str(e)], {}
    detected = _detected(prompt)
    if declared is not None:
        missing = [r for r in detected if r not in resolved]
        if missing:
            problems.append("提示裡有沒有宣告的資料：" + "、".join(f"「{_describe(r)['label']}」" for r in missing[:5]))
    origins = {**detected, **resolved}
    for ref, src_pid in sorted(origins.items()):
        info = _describe(ref)
        if project_id is None:
            problems.append(f"「{info['label']}」屬於專題資料，但這次呼叫沒有指定專題")
            continue
        if src_pid != project_id and not cross_project_allowed(src_pid, project_id):
            problems.append(f"「{info['label']}」屬於另一個專題，沒有跨專題授權")
            continue
        if info["types"] & NEVER_TYPES:
            problems.append(f"「{info['label']}」是名單，不能送外部模型")
            continue
        if info["kind"] == "document" and info["types"] and info["types"] <= COURSE_TYPES:
            continue  # 老師的課程資料
        if not permissions.allowed("send:content", ref):
            problems.append(f"「{info['label']}」還沒有授權送外部模型")
        if info["kind"] == "document":
            need = _all_members(src_pid) if info["types"] & GROUP_TYPES else []
        elif info.get("members"):
            need = info["members"]
        elif info["kind"] == "version":
            need = _task_members(info["id"]) or _all_members(src_pid)
        else:
            need = _all_members(src_pid)  # 作者不明，視為小組共同內容
        miss = [m for m in need if not consent_ok(m, tier)]
        if miss:
            problems.append(f"「{info['label']}」有 {len(miss)} 位組員沒有同意目前方案的資料使用說明")
    return not problems, problems, origins


# ---------- 呼叫 ----------
def _log(job_id, purpose, mock, redacted, inp, out, status, error, started, provider, *, project_id=None,
         declared=None, resolved=None, output=None, chosen_model=None):
    fp = None
    if status == "成功" and resolved and output is not None:
        fp = json.dumps(provenance.fingerprint(output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)))
    return db.execute("INSERT INTO model_calls (job_id, purpose, provider, model, mock, redacted, input_chars, output_chars, status,"
                      " error, started_at, finished_at, project_id, declared_sources, resolved_sources, output_fingerprint)"
                      " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (job_id, purpose, "模擬" if mock else provider, "mock" if mock else (chosen_model or llm.main_model()),
                       int(mock), int(redacted), inp, out, status, error, started, db.now(), project_id,
                       None if declared is None else json.dumps(sorted(declared)),
                       json.dumps(sorted(resolved)) if resolved is not None else None, fp))


def _prepare(purpose, prompt, *, system, job_id, names, project_id, declared):
    """送出前的共用檢查（一般呼叫與串流共用，不各自維護）：來源展開、授權、方案、費用、資料範圍、去識別、外洩檢查。
    通過時回傳送出用的內容與紀錄需要的資訊。沒通過時記一筆「被拒絕」並丟出 GateRefused。"""
    mock = is_mock()
    if declared is None and provenance.reads() is not None:
        declared = sorted(provenance.reads())  # 移植中的流程：組合提示時讀進來的文件就是宣告
    started = db.now()
    names = list(dict.fromkeys(list(names or []) + people(project_id)))
    prof = profile() or {}
    provider = prof.get("provider", "未聲明")
    full = (system or "") + "\n" + (prompt or "")
    log = dict(project_id=project_id, declared=declared)

    def refuse(reason):
        _log(job_id, purpose, mock, True, len(prompt or "") + len(system or ""), 0, "被拒絕", reason[:300], started, provider, **log)
        raise GateRefused(reason)

    # 來源一律展開與比對（模擬模式也做，紀錄才完整，之後的摘要也追得回原始資料）
    try:
        resolved = provenance.resolve(sorted(set(provenance.flow_refs()) | set(declared or [])))
        matches = provenance.detect(full)
        detected = _detected(full,matches=matches)
        origins = {**detected, **resolved}
    except provenance.SourceError as e:
        refuse(str(e))
    from core import formal
    if getattr(provenance._local,'intake_ids',set()) and not (formal.enabled() and project_id is None and purpose=='建案文字分析'):
        refuse('建案暫存附件僅可用於正式工作區的本機建案分析。')
    route=None
    if formal.enabled():
        # Prefer local for any data lacking explicit cloud consent.
        # Formal global conversations contain cross-project summaries, and Moodle
        # imports live in intake metadata rather than authorized document refs. Keep both local.
        from core import intake
        basis=intake.profile(project_id) if project_id else {}
        imported=any(d.get("source")=="學習平台" for docs in basis.get("stage_sources",{}).values() for d in docs) or any(c.get("origin", "").startswith("Moodle") for c in basis.get("courses",[])) or any(a.get("assignment") for areas in basis.get("areas",{}).values() for a in areas)
        cloud_ok=bool(project_id and not imported and prof.get("tier")=="免費" and prof.get("provider")=="Gemini" and permissions.allowed("model:external"))
        if cloud_ok:
            cloud_ok=check(project_id,full,"免費",declared)[0] and all(permissions.allowed("send:content",ref) for ref in origins)
        try: route=formal.choose(purpose,cloud_ok)
        except RuleViolation as e: refuse(str(e))
        provider=route[0]
        if provider=="Ollama":
            detected=_local_sources(project_id,full,detected,resolved,matches)
            origins={**detected,**resolved}
            if any(owner!=project_id and (project_id is None or not cross_project_allowed(owner,project_id)) for owner in origins.values()):
                refuse("本機資料來源超出專題範圍。")
            if declared is not None and any(ref not in resolved for ref in detected):
                refuse("本機提示包含未宣告的資料來源。")
    local=bool(route and route[0]=="Ollama")
    if not mock and not local:
        try:
            permissions.require("model:external")
        except permissions.PermissionDenied as e:
            refuse(str(e))
        if prof.get("tier") not in TIERS:
            refuse("還沒有聲明模型服務方案（免費或付費），不知道資料會怎麼被使用，先不送出。")
        if prof["tier"] == "付費" and not permissions.allowed("cost:model"):
            refuse("付費方案會產生費用，需要先授權費用（cost:model）。額外費用預設為 0。")
        ok, problems, origins = check(project_id, full, prof["tier"], declared)
        if not ok:
            refuse("資料範圍未授權：" + "、".join(problems))
    protected=[]
    if not mock and not local and purpose in ("對話","對話委派判斷","風格潤飾"):
        for ref in origins:
            if ref.startswith("document:") and "作業要求" in _describe(ref)["types"]:
                if not permissions.allowed("send:content",ref):
                    refuse("尚未個別授權作業要求。")
                protected.append(ref)
    p, m1 = redact(prompt, names)
    s, m2 = redact(system, names) if system else (None, {})
    mapping = {**m1, **m2}
    left = leaks(p + (s or ""), names)
    if left and not mock:
        refuse("去識別後仍有識別資料：" + "、".join(dict.fromkeys(left)))
    return {"mock": mock, "p": p, "s": s, "mapping": mapping, "started": started, "provider": provider, "log": log,
            "full": full, "tier": prof.get("tier"), "names": tuple(names),
            "origins": origins, "protected":protected, "inp": len(p) + len(s or ""), "formal_route":route}


def validate_dispatch(model, prompt, system):
    """Run under the same SQLite writer lock as the outgoing reservation or final dispatch."""
    pid, _, _ = attempt_scope()
    pre = getattr(_ctx, "prepared", None)
    if not pre or pre["mock"] or is_mock() or pre["log"]["project_id"] != pid:
        raise GateRefused("缺少有效的傳送前檢查。")
    expected = llm.mask_ids(pre["p"])
    instruction = llm.mask_ids(pre["s"]) if pre["s"] else pre["s"]
    if not pre.get("formal_route") and model.startswith("gemma") and instruction:
        expected, instruction = instruction + "\n\n" + expected, None
    if (prompt, system or None) != (expected, instruction or None):
        raise GateRefused("傳送內容與已檢查內容不同。")
    if pre.get("formal_route") and pre["formal_route"][0]=="Ollama":
        if model!=pre["formal_route"][1]: raise GateRefused("模型已變更。")
        resolved=provenance.resolve(sorted(set(provenance.flow_refs())|set(pre["log"]["declared"] or [])))
        matches=provenance.detect(pre["full"])
        detected=_detected(pre["full"],matches=matches)
        current={**_local_sources(pid,pre["full"],detected,resolved,matches),**resolved}
        if current!=pre["origins"] or any(owner!=pid and (pid is None or not cross_project_allowed(owner,pid)) for owner in current.values()):
            raise GateRefused("本機資料來源已異動。")
        return
    if pre.get("formal_route"):
        from core import formal,intake
        basis=intake.profile(pid) if pid else {}
        if (not pid or model!=pre["formal_route"][1] or model not in formal.settings().get("cloud",[])
                or any(d.get("source")=="學習平台" for docs in basis.get("stage_sources",{}).values() for d in docs)
                or any(c.get("origin","").startswith("Moodle") for c in basis.get("courses",[]))
                or any(a.get("assignment") for areas in basis.get("areas",{}).values() for a in areas)):
            raise GateRefused("專題來源或 Gemini 授權已異動。")
    if pre.get("formal_route") and (not permissions.allowed("model:external") or any(not permissions.allowed("send:content",ref) for ref in pre["origins"])):
        raise GateRefused("Gemini 外傳授權已異動。")
    prof = profile() or {}
    if prof.get("tier") != pre["tier"] or prof.get("provider") != pre["provider"]:
        raise GateRefused("模型方案已變動。")
    ok, _, current = check(pid, pre["full"], pre["tier"], pre["log"]["declared"])
    if not ok or current != pre["origins"] or any(not permissions.allowed("send:content",ref) for ref in pre.get("protected",())):
        raise GateRefused("資料來源、個別外傳授權或成員同意已變動，停止送出。")
    if leaks(prompt + (system or ""), list(pre["names"]) + people(pid)):
        raise GateRefused("去識別範圍已變動。")


def _done(job_id, purpose, pre, out_text_or_obj, size):
    result = out_text_or_obj
    call_id = _log(job_id, purpose, pre["mock"], True, pre["inp"], size, "成功", None, pre["started"], pre["provider"], **pre["log"],
                   resolved=pre["origins"], output=result)
    if pre["origins"]:
        provenance.note(f"call:{call_id}")  # 同一流程的後續呼叫自動帶上這次的來源
    _last.call_id = call_id
    return call_id


def _call(purpose, prompt, *, system, task, job_id, names, model, project_id, want_json, declared=None):
    pre = _prepare(purpose, prompt, system=system, job_id=job_id, names=names, project_id=project_id, declared=declared)
    pre["log"]["chosen_model"] = pre["formal_route"][1] if pre.get("formal_route") else model or llm.main_model()
    p, s, mapping = pre["p"], pre["s"], pre["mapping"]
    try:
        with _sending(project_id, purpose, pre):
            out = (llm.generate_json(p, model=model, system=s, task=task) if want_json
                   else llm.generate(p, model=model, system=s, task=task))
    except Exception as e:
        _log(job_id, purpose, pre["mock"], True, pre["inp"], 0, "失敗", f"{type(e).__name__}：{e}"[:300], pre["started"],
             pre["provider"], **pre["log"], resolved=pre["origins"])
        raise
    result = restore(out, mapping)
    size = len(json.dumps(out, ensure_ascii=False)) if want_json else len(out or "")
    _done(job_id, purpose, pre, result, size)
    return result, pre["mock"]


class _Restorer:
    """串流時逐段還原去識別標記。標記可能被切在兩段之間，所以尾端沒有收尾的「⟦…」先留著，等下一段再還原。"""

    def __init__(self, mapping):
        self.mapping, self.buf = mapping, ""

    def feed(self, chunk):
        self.buf += chunk
        cut = len(self.buf)
        i = self.buf.rfind("⟦")
        if i != -1 and "⟧" not in self.buf[i:] and len(self.buf) - i <= 24:
            cut = i
        ready, self.buf = self.buf[:cut], self.buf[cut:]
        return restore(ready, self.mapping)

    def flush(self):
        rest, self.buf = self.buf, ""
        return restore(rest, self.mapping)


STREAM_MAX_SECONDS = 180   # 一次串流最長時間，超過就中斷並保留已經產生的部分


def stream_text(purpose, prompt, *, project_id, sources, on_delta, system=None, task="", job_id=None, names=(), model=None,
                max_seconds=None):
    """真正的模型串流（D6a）。檢查與一般呼叫相同（_prepare），模型每送來一段就還原標記並呼叫 on_delta(累積的文字)。
    on_delta 丟出例外（例如組長中止）會停止串流，已經產生的部分由呼叫端保留。回傳 (完整文字, 是否模擬)。
    中斷、逾時或中止都記一筆「失敗」的呼叫紀錄（含已產生的字數），不偽造完整回答。"""
    import time as _time
    if sources is None:
        raise GateRefused("新核心的模型呼叫必須宣告資料來源。")
    pre = _prepare(purpose, prompt, system=system, job_id=job_id, names=names, project_id=project_id, declared=list(sources))
    pre["log"]["chosen_model"] = pre["formal_route"][1] if pre.get("formal_route") else model or llm.main_model()
    rest = _Restorer(pre["mapping"])
    text, raw = "", 0
    t0 = _time.monotonic()
    limit = STREAM_MAX_SECONDS if max_seconds is None else max_seconds
    try:
        with _sending(project_id, purpose, pre):
            for chunk in llm.generate_stream(pre["p"], model=model, system=pre["s"], task=task):
                raw += len(chunk)
                piece = rest.feed(chunk)
                if piece:
                    text += piece
                    on_delta(text)
                if _time.monotonic() - t0 > limit:
                    raise llm.StreamInterrupted(f"模型串流超過 {limit} 秒，已停止並保留已產生的部分", partial=text)
        tail = rest.flush()
        if tail:
            text += tail
            on_delta(text)
    except BaseException as e:
        _log(job_id, purpose, pre["mock"], True, pre["inp"], raw, "失敗",
             ("單次驗證失敗" if purpose=="單次合成串流" else f"{type(e).__name__}：{e}（串流已產生 {len(text)} 字）"[:300]), pre["started"], pre["provider"], **pre["log"],
             resolved=pre["origins"])
        raise
    _done(job_id, purpose, pre, text, raw)
    return text, pre["mock"]


_last = threading.local()


def last_call_id():
    """這個執行緒最近一次成功呼叫的編號，可以當作 call:N 宣告給後續流程。"""
    return getattr(_last, "call_id", None)


def generate_json(purpose, prompt, *, system=None, task="", job_id=None, names=(), model=None, project_id=None, sources=None):
    """回傳 (結果, 是否模擬)。sources：用到的資料（例如 ["version:12"]），新核心一定要給。"""
    return _call(purpose, prompt, system=system, task=task, job_id=job_id, names=names, model=model,
                 project_id=project_id, want_json=True, declared=sources)


def send_json(purpose, prompt, *, project_id, sources, system=None, task="", job_id=None, names=(), model=None):
    """新核心用：一定要宣告來源（沒有用到任何資料就給空清單）。回傳 (結果, 是否模擬)。"""
    if sources is None:
        raise GateRefused("新核心的模型呼叫必須宣告資料來源。")
    return generate_json(purpose, prompt, system=system, task=task, job_id=job_id, names=names, model=model,
                         project_id=project_id, sources=list(sources))


def call_json(purpose, prompt, *, project_id, system=None, task="", model=None, job_id=None, names=()):
    """舊版流程用（沒有宣告來源，以內容比對與流程範圍為準）：只回傳結果。"""
    return generate_json(purpose, prompt, system=system, task=task, job_id=job_id, names=names, model=model,
                         project_id=project_id)[0]


def call_text(purpose, prompt, *, project_id, system=None, task="", model=None, job_id=None, names=(), sources=None):
    return _call(purpose, prompt, system=system, task=task, job_id=job_id, names=names, model=model,
                 project_id=project_id, want_json=False, declared=sources)[0]


def status():
    """給畫面與診斷用：目前的閘道設定（不含秘密）。"""
    prof = profile()
    return {"mock": is_mock(), "profile": prof, "model_external": permissions.allowed("model:external"),
            "cost_model": permissions.allowed("cost:model"),
            "disclosure": _disclosure(prof["tier"]) if prof else None}

def attempt_scope():
    if not via_gate() or not getattr(_ctx,"budget",None):
        raise GateRefused("模型傳輸必須經過閘道並有專題額度。")
    return _ctx.budget
