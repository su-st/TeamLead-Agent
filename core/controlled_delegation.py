"""Project-scoped, individually approved single-purpose control runs."""
import contextlib
import json

import db
import skills
from core import confirmations, datasource, evidence_review as evidence, gate, jobs, model_budget
from core.tx import RuleViolation, StaleWrite, transaction

ACTION = "specialist.control"


def binding(pid, kind):
    source = datasource.current(pid)
    state = model_budget.status(pid)
    plan = state["current"]
    if (source["data_type"] != "控制" or state["isolated"] or gate.is_mock()
            or not plan or plan["mode"] != "免費專題" or plan["blocked"] or plan["pending"]
            or plan["limit"] or plan["ceiling"]):
        raise RuleViolation("專業委派需控制專題、有效的免費專題額度，且無未核對預留。")
    model = plan["model"]
    if kind == "目標證據審查":
        if (not plan["review_model"] or plan["review_model"] == model or plan["review_revoked"]
                or plan["review_calls"] <= plan["review_attempts"]):
            raise RuleViolation("目標證據審查需獨立審核模型及可用次數。")
        model = plan["review_model"]
    return dict(mock=False, budget=plan["id"], models=[model], source_rev=source["rev"],
                budget_rev=state["rev"], expires=plan["expires"])


def material(pid, kind, data):
    """Use an allowlist for task fields. Never include code, paths or member records."""
    if kind == "目標證據審查":
        text, system, _, refs = evidence.review_material(pid, data)
        return "檢查目標", text, system, refs
    if kind in ("回饋歸納", "修訂歸納"):
        text, system, _, refs, _, _ = evidence.learn_material(pid, data)
        return "歸納寫作規則", text, system, refs
    if kind == "程式範本":
        fields = ("code", "name", "task_type", "description", "criteria", "deliverable")
        system, _ = skills.system_for("code-template", project_id=pid, form="程式")
        return kind, json.dumps({k:data.get(k) for k in fields}, ensure_ascii=False), system, []
    if kind == "資源風險分析":
        if not 1 <= len(data) <= 100:
            raise RuleViolation("單次分析限一至一百件任務。")
        evidence.schedule(data)
        return kind, json.dumps(data, ensure_ascii=False), "依截止與依賴提出排序建議及風險，不假設額度或自動修改行程。", []
    if kind == "討論擷取":
        system, _ = skills.system_for("discussion-extract", project_id=pid)
        return "整理討論資料", data["text"], system, [f"document:{data['id']}"]
    if kind == "範例歸納":
        system, _ = skills.system_for("writing-style", project_id=pid)
        system+="\n先逐字引用輸入原句作為例句，不含其他標點，再列內容。無可核對的寫作規則就回空陣列。"
        return "歸納寫作規則", data["text_content"], system, [f"version:{data['id']}"]
    if kind == "題目檢查":
        system, _ = skills.system_for("topic-suggest", project_id=pid)
        return kind, data["topic"] + "\n" + (data["note"] or ""), system, []
    raise RuleViolation("未定義的委派範圍。")


def scope(pid, kind, data):
    from core.specialists import digest
    purpose, text, system, refs = material(pid, kind, data)
    if not text or not text.strip() or len(text) > 60000:
        raise RuleViolation("文字空白或超出單次範圍。")
    grants = []
    for ref in refs:
        rows = db.query("""SELECT id FROM permissions WHERE scope='send:content' AND resource=?
            AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?) ORDER BY id DESC LIMIT 1""",
                        (ref, db.now()))
        if not rows:
            raise RuleViolation(f"須先個別授權 {ref}。")
        grants.append(rows[0]["id"])
    members = sorted(gate._all_members(pid))
    if any(not gate.consent_ok(m, "免費") for m in members):
        raise RuleViolation("組員尚未全數同意目前方案。")
    consents = [db.query("SELECT max(id) AS id FROM member_consents WHERE member_id=? AND scope='傳送外部模型'",
                         (m,))[0]["id"] for m in members]
    full = (system or "") + "\n" + text
    ok, _, origins = gate.check(pid, full, "免費", refs)
    if not ok or any(owner != pid for owner in origins.values()):
        raise RuleViolation("來源不完整、跨專題或授權不足。")
    return dict(purpose=purpose, refs=refs, size=len(text), fingerprint=digest(full),
                permissions=digest([grants, members, consents]))


def parent_ok(pid, parent, status):
    if parent is None:
        return
    rows = db.query("""SELECT j.status,j.lease_until FROM jobs j JOIN messages m ON m.job_id=j.id
        JOIN conversations v ON v.id=m.conversation_id WHERE j.id=? AND j.project_id=? AND v.project_id=?
        AND j.kind='對話回覆' AND j.depth=0 AND j.cancel_requested=0 AND m.role='agent' AND m.status!='中止'""",
                    (parent, pid, pid))
    if not rows or rows[0]["status"] != status or (status == "執行中" and (rows[0]["lease_until"] or "") <= db.now()):
        raise StaleWrite("主對話未完成、已中止或不屬於此專題。")
    if db.get_meta(f"stop-specialists:{parent}"):
        raise StaleWrite("已停止本回覆的協作。")


def _local_grant(c,pid,kind,plan):
    from core import station
    if not plan or not plan.get("local_advice") or kind not in ("資源風險分析","題目檢查"):
        return None
    station.require("Ollama")
    if plan["mode"]!="免費專題" or plan["closed"] or plan["expires"]<=db.now() or plan["scope_id"]!=model_budget._scope(c,plan["mode"]):
        raise RuleViolation("本機自主協作範圍失效。")
    row=c.execute("""SELECT id,payload FROM confirmations WHERE action='model.budget' AND project_id=?
                   AND status='已執行' ORDER BY id DESC LIMIT 1""",(pid,)).fetchone()
    if row:
        original=json.loads(row["payload"])
        if original.get("local_advice") is True and all(original[k]==plan[k] for k in ("id","scope_id","model","mode","calls","pid")):
            return row["id"]
    raise RuleViolation("本機建議缺少專題授權。")


def request(pid, kind, p, parent, data):
    from core.specialists import digest
    parent_ok(pid, parent, "執行中")
    access = scope(pid, kind, data)
    key = "controlled:" + digest([pid, kind, p, parent, access])
    with transaction() as c:
        grant=_local_grant(c,pid,kind,model_budget._read(c,p["budget"]))
        if grant and not access["refs"]:
            old=c.execute("SELECT id FROM jobs WHERE idempotency_key=?",(key,)).fetchone()
            if old:
                return {"job_id":old[0]}
            if parent and c.execute("SELECT COUNT(*) FROM jobs WHERE parent_job_id=?",(parent,)).fetchone()[0]>=3:
                raise RuleViolation("單次對話至多三件委派。")
            jid,_=jobs.create(kind,p["stage"]+" · "+kind,project_id=pid,conn=c,parent_job_id=parent,
                              payload=dict(p,approval=grant,access=access,local_advice=True),
                              idempotency_key=key,created_by="主控Agent")
            c.execute("UPDATE jobs SET max_attempts=1 WHERE id=?",(jid,))
            return {"job_id":jid}
    payload = dict(pid=pid, kind=kind, parent=parent, job=p, access=access, key=key)
    fields = {"程式範本":"指定任務代號、名稱、類型、描述、標準與交付格式",
              "資源風險分析":"本階段任務代號、名稱、期限、相依、工作量、完成情形及版本",
              "目標證據審查":"本階段目標、標準及課程文件全文", "題目檢查":"僅題目及說明，不含評分依據",
              "修訂歸納":"兩版修改片段"}.get(kind, "指定文件或版本文字")
    cid = confirmations.request(ACTION, "控制專題外傳 · " + kind, payload, project_id=pid,
        source_entry="任務頁", dedup_key=key, replace_pending=False, expires_at=p["expires"],
        impact=[f"{p['stage']} · {fields} · {access['size']} 字，另含系統指示",
                "來源 " + (", ".join(access["refs"]) or str(p["target"] or "本階段")) + " · " + access["fingerprint"][:12],
                f"{(gate.profile() or {}).get('provider','未聲明')} 免費 · {p['models'][0]} · 額度 {p['budget']} · 限合成資料，請先核實無個資",
                "核准限一次預留，失敗不重送，占用共同額度。此確認不代表正式驗收。"])
    return {"confirmation_id":cid}


def check(p):
    from core.specialists import _fresh
    pid, kind, job = p["pid"], p["kind"], p["job"]
    parent_ok(pid, p["parent"], "完成")
    data = _fresh(pid, kind, job)
    if any(job[k] != v for k,v in binding(pid, kind).items()) or scope(pid, kind, data) != p["access"]:
        raise StaleWrite("委派內容、模型、來源或授權有異動。")


def enqueue(p, by):
    with transaction() as c:
        confirmations.guard(c)
        old = c.execute("SELECT id FROM jobs WHERE idempotency_key=?", (p["key"],)).fetchone()
        if old:
            return {"job_id":old[0]}
        check(p)
        if p["parent"] and c.execute("SELECT count(*) FROM jobs WHERE parent_job_id=?", (p["parent"],)).fetchone()[0] >= 3:
            raise RuleViolation("單次對話至多三件委派。")
        row = c.execute("SELECT id FROM confirmations WHERE dedup_key=? AND action=? AND status='核准'",
                        (p["key"], ACTION)).fetchone()
        if not row:
            raise RuleViolation("缺少有效確認。")
        jid, _ = jobs.create(p["kind"], p["job"]["stage"]+" · "+p["kind"], project_id=p["pid"],
            payload=dict(p["job"], approval=row[0], access=p["access"]), idempotency_key=p["key"],
            parent_job_id=p["parent"], conn=c, created_by=by)
        c.execute("UPDATE jobs SET max_attempts=1 WHERE id=?", (jid,))
        return {"job_id":jid}


confirmations.register(ACTION, label="控制專題單項外傳", check=check, execute=enqueue, idempotent=True)


@contextlib.contextmanager
def pinned(ctx):
    from core.specialists import _fresh, digest
    job, p = ctx.job, ctx.payload

    def validate(c, pid, purpose, model, plan, *, dispatch):
        if p["mock"]:
            raise RuleViolation("演練工作不得轉成真實傳送。")
        pre = getattr(gate._ctx, "prepared", None)
        if p.get("local_advice"):
            grant=_local_grant(c,pid,job["kind"],plan)
            if not grant or p["approval"]!=grant or p["access"]["refs"] or purpose!=job["kind"]:
                raise RuleViolation("超出自主建議範圍。")
            original={k:v for k,v in p.items() if k not in ("approval","access","local_advice")}
            idem="controlled:"+digest([pid,job["kind"],original,job["parent_job_id"],p["access"]])
            row=c.execute("""SELECT id FROM jobs WHERE id=? AND project_id=? AND worker=? AND status='執行中'
                       AND lease_until>? AND cancel_requested=0 AND idempotency_key=?""",
                       (ctx.job_id,pid,ctx.worker,db.now(),idem)).fetchone()
        else:
            row = c.execute("""SELECT j.id FROM jobs j JOIN confirmations a ON a.dedup_key=j.idempotency_key
              WHERE j.id=? AND j.project_id=? AND j.worker=? AND j.status='執行中' AND j.lease_until>?
              AND j.cancel_requested=0 AND a.id=? AND a.project_id=j.project_id AND a.action=? AND a.status IN ('核准','已執行')""",
              (ctx.job_id, pid, ctx.worker, db.now(), p["approval"], ACTION)).fetchone()
        if not row or pid != job["project_id"] or plan["id"] != p["budget"] or model != p["models"][0]:
            raise RuleViolation("專業工作租約、核准或模型不符。")
        parent_ok(pid, job["parent_job_id"], "完成")
        access = p["access"]
        source = datasource.current(pid, conn=c)
        if (not pre or pre["mock"] or purpose != access["purpose"] or source["data_type"] != "控制"
                or source["rev"] != p["source_rev"] or model_budget._head(c,pid)["rev"] != p["budget_rev"]
                or digest(pre["full"]) != access["fingerprint"] or pre["log"]["declared"] != access["refs"]
                or scope(pid, job["kind"], _fresh(pid, job["kind"], p)) != access):
            raise RuleViolation("專業委派傳送前驗證失敗。")

        key = "control-reservation:" + str(p["approval"])
        if p.get("local_advice"):
            key+=":local:"+str(ctx.job_id)
        if dispatch:
            if not c.execute("SELECT 1 FROM meta WHERE key=? AND value=?", (key,str(ctx.job_id))).fetchone():
                raise RuleViolation("缺少原委派預留。")
        elif not c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES (?,?)", (key,str(ctx.job_id))).rowcount:
            raise RuleViolation("此確認已預留過，禁止再次送出。")

    token = model_budget.delegation_ticket.set(validate)
    try:
        yield
    finally:
        model_budget.delegation_ticket.reset(token)

def _style_candidate(content):
    return any(word in content for word in
               ("句","語氣","段落","標點","用詞","措辭","避免","採用","使用","寫作","表述","格式","引用","開頭","結尾","數字","字詞","主詞","動詞","形容詞","敘述"))


def execute(ctx,pid,kind,data):
    _, prompt, system, refs = material(pid,kind,data)
    args = dict(project_id=pid, model=ctx.payload["models"][0], system=system, sources=refs, job_id=ctx.job_id)
    if kind == "程式範本":
        text = gate.call_text("程式範本", prompt, task="code_template", **args)
        if not text.strip():
            raise RuleViolation("沒有可用的範本。")
        return {"範本":text.strip()}
    if kind == "討論擷取":
        out, mock = gate.send_json("整理討論資料", prompt, task="discussion_extract", **args)
    elif kind == "題目檢查":
        out, mock = gate.send_json("題目檢查", prompt, task="topic_check", **args)
    elif kind == "範例歸納":
        out, mock = gate.send_json("歸納寫作規則", prompt, task="style_learn", **args)
    else:
        raise RuleViolation("沒有對應的專業流程。")
    if mock or not isinstance(out,dict):
        raise RuleViolation("模型回覆或模式不符。")
    if kind == "題目檢查":
        return {"檢查範圍":"僅題目及說明，未核對評分標準","整體說明":str(out.get("整體說明","")),
                "可能較難":[x for x in out.get("可能較難",[]) if isinstance(x,dict)]}
    discussion = kind == "討論擷取"
    entries = out.get("老師要求" if discussion else "規則")
    if not isinstance(entries,list) or len(entries)>40:
        raise RuleViolation("回覆格式或數量不符。")
    valid=[]
    for entry in entries:
        if not isinstance(entry,dict):
            continue
        quote=entry.get("原文" if discussion else "例句")
        content=entry.get("內容")
        if not isinstance(content,str) or not content.strip() or len(content)>500:
            continue
        if len(evidence.locate(quote,[dict(id=data["id"],text=prompt,name=refs[0])]))==1:
            if not discussion and not _style_candidate(content):
                continue
            candidate={"內容":content,"原文":quote}
            if candidate not in valid:
                valid.append(candidate)
    if discussion:
        return dict(items=valid,dropped=len(entries)-len(valid))
    return {"候選規則":valid,"未核對":len(entries)-len(valid)}
