"""代表性 Agent 流程：成果送審 → 正式進度更新。

    送審（上傳檔案或自然語言定稿）
      → 1 收件與成果完整性核驗（程式）
      → 2 隱私與授權檢查（真的要送外部模型時：授權與組員同意）
      → 3 審核 Agent 逐項判斷驗收標準（模型，經過閘道去識別並留下紀錄）
      → 4 引文核驗（程式獨立核對：審核引用的依據是否真的在成果裡）
      → 5 依審核與核驗結果提出逐項驗收判斷（說達到卻核對不到依據的，改為無法判定）
      → 6 產生待處理事項，等組長確認（Agent 不會自己標記正式完成）
    組長確認（可以先更正個別判斷）→ 正式驗收 → 正式完成 → 正式進度更新

每一步都寫進工作佇列的步驟紀錄與工作紀錄（來源：Agent 執行紀錄、成果版本）。
模擬模式下審核結果標明「模擬審核（未呼叫模型）」，不會當成真正的模型判斷。
"""
import json
import re

import db
from core import acceptance, deliverables, events, gate, ingest, jobs, records
from core.tx import RuleViolation, transaction

FOUND = 0.85
JOB_KIND = "成果送審"


def _task(task_id):
    rows = db.query("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not rows:
        raise RuleViolation("找不到這個任務。")
    return rows[0]


def submit(task_id, name, *, data=None, filename=None, text=None, owner_member_id=None, channel="上傳", author=None,
           by="組長", kind=None, run=True, chat_source=None):
    """送審。同一個任務已經有同名成果就加一個新版本，否則建立新的成果。回傳 job_id。
    同一個版本重複送審，會找回原本的工作，不重做。"""
    t = _task(task_id)
    with transaction() as c:
        row = c.execute("SELECT d.id FROM deliverables d JOIN deliverable_tasks dt ON dt.deliverable_id=d.id"
                        " WHERE dt.task_id=? AND d.name=? AND d.status<>'已取消'", (task_id, name)).fetchone()
    did = row[0] if row else deliverables.create(t["project_id"], t["stage"], name, [task_id], kind=kind)
    with transaction() as c:
        c.execute("UPDATE deliverables SET owner_member_id=COALESCE(owner_member_id, ?), channel=COALESCE(channel, ?),"
                  " channel_status='可以確認', channel_checked_at=? WHERE id=?", (owner_member_id, channel, db.now(), did))
    vid = deliverables.add_version(did, "上傳" if data is not None else "自然語言定稿", data=data, filename=filename,
                                   text=text, author=author, uploaded_by=by)
    no = db.query("SELECT version_no FROM deliverable_versions WHERE id=?", (vid,))[0]["version_no"]
    records.add(t["project_id"], f"收到「{name}」第 {no} 版" + (f"（{author}）" if author else ""), "成果版本",
                task_id=task_id, member_id=owner_member_id, kind="成果", source_label=channel, source_ref=f"成果版本 {vid}",
                evidence="已核驗", version_id=vid, recorded_by=by)
    from core import evaluation
    evaluation.task_submitted(task_id, t["project_id"], evaluation.current_type())
    jid, _ = jobs.create(JOB_KIND, f"審核「{name}」第 {no} 版", project_id=t["project_id"],
                         payload={"task_id": task_id, "version_id": vid, "deliverable_id": did, **({"chat_source": chat_source} if chat_source else {})},
                         idempotency_key=f"review:{vid}", created_by=by)
    if run:
        run_job(jid)
    return jid


def _content(version_id, view="accepted"):
    """成果版本的文字。Word 檔有尚未定案的追蹤修訂時，預設讀「全部接受後」的內容（審核、引用核驗、跨文件一致性、
    數字比對、潤飾都用這個），view="original" 讀原稿。都在記憶體副本處理，不修改原檔。"""
    v = db.query("SELECT v.*, f.rel_path, f.original_name FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id"
                 " WHERE v.id=?", (version_id,))[0]
    if v["rel_path"]:
        from file_reader import read_text
        return read_text(v["original_name"], db.file_path(v["rel_path"]).read_bytes(), view=view) or ""
    return v["text_content"] or ""


def _normalize(s):
    return re.sub(r"\s+", "", s or "")


def _people(project_id):
    return [m["name"] for m in db.query("SELECT name FROM members WHERE project_id=?", (project_id,))]


def run_job(job_id):
    """立即執行一件送審工作（測試、命令列與舊介面用）。和常駐 worker 走同一條路：租約、checkpoint、失敗處理都相同。"""
    from core import worker
    j = jobs.get(job_id)
    if not j or j["status"] != "待執行":
        return j
    worker.run_specific(job_id)
    return jobs.get(job_id)


def _handle(ctx):
    """送審工作的處理函式（由 worker 執行）。每一步完成就寫 checkpoint。中斷後重新執行時，
    已完成的步驟直接沿用結果，已經寫進資料庫的副作用（審核、核驗、驗收判斷、待處理事項）先對帳，不重做。
    回傳 {"status": 結束狀態, "result": ..., "error": ...}。"""
    p = ctx.payload
    job_id = ctx.job_id
    t = _task(p["task_id"])
    vid = p["version_id"]
    return _steps(ctx, t, vid, p, job_id)


def _steps(ctx, t, vid, p, job_id):
    ctx.beat()
    extra = p.get("supplement")
    if extra:
        from core import chat_review
        if not db.query("SELECT 1 FROM deliverable_versions WHERE id=? AND version_no=(SELECT MAX(version_no) "
                        "FROM deliverable_versions WHERE deliverable_id=?)",(vid,p["deliverable_id"])):
            raise RuleViolation("已有較新補件，請查看最新版本。")
        slide = chat_review._slide(t["project_id"],extra)
        if not db.query("SELECT 1 FROM confirmations WHERE job_id=? AND (status='待確認' OR "
                        "(status='已過期' AND reason=?))",(extra["parent"],f"由補件審核工作 #{job_id} 接續")):
            raise RuleViolation("原審核已被處理，請核對現有結果。")
    if not ctx.done("integrity"):
        with jobs.step(job_id, "收件與成果完整性核驗") as s:
            ok, why = deliverables.check_integrity(vid)
            deliverables.add_verification(vid, "成果完整性", "通過" if ok else "不通過", why or "雜湊值與建立時相同")
            if not ok:
                raise RuleViolation(f"成果完整性核驗沒有通過：{why}")
            secs = ingest.build_sections(vid)  # 讀不到時會通知組長並停止
            text = "\n".join(x["text"] for x in secs)
            mapped = sum(1 for x in secs if x["task_id"])
            s["detail"] = f"通過，取得 {len(text)} 字，切成 {len(secs)} 段（{mapped} 段已對應任務）"
        ctx.save("integrity", len(text))
    if not ctx.done("program_checks"):  # D4：舊版程式核驗警告移到新核心，同一個版本只做一次（多個任務共用）
        fn = db.query("SELECT f.original_name FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id WHERE v.id=?", (vid,))
        is_nb = bool(fn and fn[0]["original_name"] and fn[0]["original_name"].lower().endswith(".ipynb"))
        if not is_nb and not db.query("SELECT 1 FROM verifications WHERE version_id=? AND check_name IN ('文獻對照', '數字與ipynb輸出')",
                                      (vid,)):
            from core import doc_checks
            with jobs.step(job_id, "程式核驗（文獻對照、數字與 ipynb 輸出）") as s:
                outs = [doc_checks.literature(vid), doc_checks.numbers_vs_notebook(vid)]
                s["detail"] = "。".join(f"{o['check']}：{o['result']}" for o in outs)
        if not is_nb and not db.query("SELECT 1 FROM verifications WHERE version_id=? AND check_name='表格加總'", (vid,)):
            from core import table_checks  # D6c：表格加總，舊版本沒有做過的也會補做一次
            with jobs.step(job_id, "程式核驗（表格加總）") as s:
                o = table_checks.totals(vid)
                s["detail"] = f"{o['check']}：{o['result']}"
        if p.get("chat_source"):
            from core import chat_review
            chat_review.verify_pair(t, vid, p["chat_source"], job_id)
        if extra and not db.query("SELECT 1 FROM verifications WHERE version_id=? AND check_name='報告與簡報數據'",(vid,)):
            with jobs.step(job_id,"書面報告與簡報數據核對") as step:
                from core import doc_checks
                report = "\n".join(x["text"] for x in ingest.sections(vid))
                check = doc_checks.compare_text(report,slide["text"])
                if not check["compared"]:
                    check.update(result="無法核驗",summary="沒有同名數據可自動比對，請核對簡報。")
                step["detail"] = check["result"]+"。"+check["summary"]
                deliverables.add_verification(vid,"報告與簡報數據",check["result"],step["detail"])
        ctx.save("program_checks", True)
    secs, unmapped = ingest.sections_for_task(vid, t["id"])
    text = "\n".join(x["text"] for x in ingest.sections(vid))
    crits = acceptance.list_criteria(t["id"])
    if not crits:
        raise RuleViolation("這個任務還沒有驗收標準，請先在任務的完成標準寫下要怎麼驗收。")
    ctx.beat()
    with jobs.step(job_id, "隱私與授權檢查") as s:  # 每次都重新檢查（中斷期間授權可能已經撤回）
        owners = _owners(t["id"], p["deliverable_id"])
        from core import formal
        if formal.enabled() and formal.status()["local_enabled"]:
            s["detail"] = "正式模式：未獲外傳授權的成果只使用本機模型，送出前仍檢查來源。"
        elif gate.is_mock():
            s["detail"] = "模擬模式，不會送任何內容到外部模型"
        else:
            prof = gate.profile()
            if not prof:
                events.emit("要送外部模型審核前，請先聲明模型服務方案（免費或付費）", "需要設定", project_id=t["project_id"],
                            task_id=t["id"], job_id=job_id, needs_action=True, dedup_key=f"need-profile:{job_id}",
                            detail="不同方案的資料使用條款不同，組員同意要針對實際方案。也可以改由你自己審核。")
                s["detail"] = "沒有服務方案聲明，暫停"
                s["status"] = "略過"
                return {"status": "等待確認", "error": "需要聲明模型服務方案"}
            missing = [m["name"] for m in owners if not gate.consent_ok(m["id"], prof["tier"])]
            if missing:
                events.emit(f"「{t['name']}」的成果要送外部模型審核，需要先取得 {len(missing)} 位組員的同意", "需要同意",
                            project_id=t["project_id"], task_id=t["id"], job_id=job_id, needs_action=True,
                            detail="還沒有同意目前方案（" + prof["tier"] + "）資料使用說明的成員：" + "、".join(missing) + "。也可以改由你自己審核。")
                s["detail"] = "缺少組員同意，暫停"
                s["status"] = "略過"
                return {"status": "等待確認", "error": "需要組員同意"}
            s["detail"] = "已授權，組員都已同意，送出前會遮蔽姓名與學號"
    ctx.beat()
    rid = ctx.checkpoint.get("review_id")
    if rid is None:  # 對帳：上次中斷前可能已經存好審核，只是沒來得及寫 checkpoint
        done = db.query("SELECT id FROM reviews WHERE job_id=? AND status='完成' ORDER BY id DESC LIMIT 1", (job_id,))
        rid = done[0]["id"] if done else None
    if rid is None:
        with jobs.step(job_id, "審核 Agent 逐項判斷") as s:
            out, mock, wrules = _ask_reviewer(t, crits, secs, job_id, vid, unmapped)
            items = _match_items(out, crits)
            from core import formal, review_evidence, chat_review
            if formal.enabled():
                for criterion, item in items:
                    if not (extra and chat_review.needs_slides(criterion["content"])):
                        review_evidence.guard_quote(criterion["content"],item,secs)
            if extra:
                for cr,item in items:
                    if not chat_review.needs_slides(cr["content"]) or item["結果"]!="達到":
                        continue
                    if re.search("書面|報告|論文",cr["content"]):
                        match=chat_review.locate(item.get("報告依據",""),secs)
                        if not match or not match["exact"]:
                            item.update(結果="無法判斷",說明="簡報之外仍缺可逐字核對的報告引文。")
                        else:
                            item["說明"]=item.get("說明","")+f" 報告第 {match['seq']} 段："+item["報告依據"]
            elif p.get("chat_source"):
                from core import chat_review
                for cr, item in items:
                    if chat_review.needs_slides(cr["content"]) and item["結果"]=="達到":
                        item.update(結果="無法判斷", 說明="此項涉及簡報。請補充實際簡報，或核對這項標準是否適用於本次書面成果。")
            if p.get("chat_source") and db.query("SELECT 1 FROM verifications WHERE version_id=? AND check_name IN ('跨文件一致性','報告與簡報數據') AND result='不通過'", (vid,)):
                for _, item in items:
                    if item["結果"] == "達到":
                        item.update(結果="無法判斷", 說明="文件間數據有衝突，請查看比對紀錄並核實。" + item.get("說明",""))
            with transaction() as c:  # 審核、逐項判斷、風格建議一起寫入，不會只存一半
                rid = deliverables.start_review(vid, reviewer="審核Agent", model="mock" if mock else None, job_id=job_id, conn=c)
                deliverables.finish_review(rid, [{"task_id": t["id"], "criterion_id": cr["id"], "result": r["結果"],
                                                  "explanation": r.get("說明"), "quote": r.get("依據"),
                                                  "suggestion": r.get("修改建議")} for cr, r in items], conn=c)
                n_style = _save_style(c, rid, vid, t["id"], out.get("風格建議"), wrules, text)
            s["detail"] = (("模擬審核（未呼叫模型）：" if mock else "") + "、".join(f"{name} {n}" for name, n in _count(items))
                           + (f"，風格建議 {n_style} 項" if n_style else "") + ("（整份成果都沒有對應到這個任務，看了全部段落）" if unmapped else ""))
    ctx.save("review_id", rid)
    mock = db.query("SELECT model FROM reviews WHERE id=?", (rid,))[0]["model"] == "mock"
    stored = db.query("SELECT * FROM review_items WHERE review_id=? ORDER BY id", (rid,))
    by_crit = {c["id"]: c for c in crits}
    pairs = [(by_crit[i["criterion_id"]], i) for i in stored if i["criterion_id"] in by_crit]
    ctx.beat()
    if not ctx.done("verified"):
        with jobs.step(job_id, "引文核驗（程式獨立核對）") as s:
            import llm
            corpus = _normalize(llm.mask_ids(text))  # 送出前學號被遮成＜學號＞，核對時原文也用同樣方式遮蔽
            from agents.review_agent import quote_score
            n = passed_n = 0
            for c, it in pairs:
                if db.query("SELECT 1 FROM verifications WHERE review_item_id=? AND check_name='引文核驗'", (it["id"],)):
                    continue  # 對帳：已經核驗過
                quote = llm.mask_ids(re.sub(r"【[^】]*】", " ", it["quote"] or ""))
                n += 1
                if not quote.strip():
                    deliverables.add_verification(vid, "引文核驗", "無法核驗", "審核沒有附上依據", review_item_id=it["id"])
                    continue
                score, nums_ok = quote_score(quote, corpus)
                passed = score is not None and score >= FOUND and nums_ok
                detail = (f"相似度 {score:.2f}" + ("" if nums_ok else "，數字對不上") if score is not None
                          else "依據太短無法核對")
                if p.get("chat_source"):
                    from core import chat_review
                    match = chat_review.locate(it["quote"], secs)
                    if match and match["exact"]:
                        passed = True
                        detail = f"第 {match['seq']} 段找到連續原文（統一全半形及空白）"
                    elif re.search(r"\d",it["quote"] or ""):
                        passed = False
                        detail += "。無法在同一段逐字確認含數字的引文，請核對原句。"
                if extra and chat_review.needs_slides(c["content"]):
                    found=chat_review.locate(it["quote"],[dict(seq=1,text=slide["text"])])
                    passed=bool(found and found["exact"])
                    detail="簡報中找到連續原文" if passed else "未在簡報中核實連續引文，請核對簡報原句。"
                passed_n += passed
                deliverables.add_verification(vid, "引文核驗", "通過" if passed else "不通過",
                                              detail, review_item_id=it["id"])
            s["detail"] = f"核對 {n} 項，通過 {passed_n} 項"
        ctx.save("verified")
    ctx.beat()
    if not ctx.done("proposed"):
        with jobs.step(job_id, "提出逐項驗收判斷") as s:
            proposed = []
            for c, it in pairs:
                if db.query("SELECT 1 FROM acceptance_results WHERE criterion_id=? AND version_id=? AND superseded_at IS NULL",
                            (c["id"], vid)):
                    continue  # 對帳：這一項已經有判斷
                vf = db.query("SELECT result FROM verifications WHERE review_item_id=? AND check_name='引文核驗'"
                              " ORDER BY id DESC LIMIT 1", (it["id"],))
                passed = bool(vf) and vf[0]["result"] == "通過"
                if it["result"] == "達到" and passed:
                    res = "已達成"
                elif it["result"] in ("未達到", "部分達到"):
                    res = "未達成"
                else:  # 無法判斷，或說達到卻核對不到依據
                    res = "無法判定"
                acceptance.record_result(t["id"], c["id"], vid, res, "審核Agent", review_item_id=it["id"],
                                         suggestion=it["suggestion"] or None)
                proposed.append(res)
            s["detail"] = "、".join(f"{k} {proposed.count(k)}" for k in ("已達成", "未達成", "無法判定") if proposed.count(k)) or "沒有新的判斷"
        ctx.save("proposed")
    ctx.beat()
    ready = not acceptance.completion_blockers(t["id"], _version_set(t["id"], vid))
    if not ctx.done("notified"):
        with jobs.step(job_id, "產生待處理事項") as s:
            if extra:
                chat_review._slide(t["project_id"],extra)
                chat_review.supersede(extra["parent"], job_id)
            dname = db.query("SELECT name FROM deliverables WHERE id=?", (p["deliverable_id"],))[0]["name"]
            own_ok = not own_blockers(t["id"], vid)
            eid = events.emit(f"「{t['name']}」的「{dname}」審核完成，請確認"
                              + ("（可以確認正式完成）" if ready else "（這份成果可以確認）" if own_ok else "（還有標準未達成）"),
                              "審核結果待確認", project_id=t["project_id"], task_id=t["id"], job_id=job_id, needs_action=True,
                              detail="審核 Agent 的判斷只是依據，正式完成要由你確認。", dedup_key=f"review-ready:{job_id}")
            from core import confirmations, notifications
            notifications.enqueue(eid)  # 審核完成通知組長（由 worker 或背景排程發送）
            # 統一確認：同一件事從對話、通知、審核畫面進入都用這個確認編號
            confirmations.request("review.confirm", f"確認「{t['name']}」的「{dname}」審核結果", {"job_id": job_id},
                                  project_id=t["project_id"], source_entry="審核", job_id=job_id,
                                  impact=["正式驗收", "正式進度"], dedup_key=f"review:{job_id}", replace_pending=False,
                                  emit_event=False)  # 上面的「審核完成，請確認」就是這件事的待處理事項
            if not db.query("SELECT 1 FROM approvals WHERE job_id=? AND status='待確認'", (job_id,)):
                events.request_approval("確認正式完成", f"任務 {t['code'] or t['id']}：{t['name']}", job_id=job_id, event_id=eid)
            if not db.query("SELECT 1 FROM work_records WHERE job_id=? AND recorded_by='審核Agent'", (job_id,)):
                records.add(t["project_id"], f"審核 Agent 完成「{t['name']}」的成果審核" + ("（模擬）" if mock else ""),
                            "Agent執行紀錄", task_id=t["id"], kind="Agent協助", source_ref=f"工作 {job_id}", evidence="已核驗",
                            job_id=job_id, version_id=vid, recorded_by="審核Agent")
            s["detail"] = "等待組長確認"
        ctx.save("notified")
    return {"status": "等待確認", "result": {"mock": mock, "ready": ready}}


def _owners(task_id, deliverable_id):
    d = db.query("SELECT owner_member_id FROM deliverables WHERE id=?", (deliverable_id,))[0]
    if d["owner_member_id"]:
        return db.query("SELECT id, name FROM members WHERE id=?", (d["owner_member_id"],))
    return db.query("SELECT m.id, m.name FROM task_assignees a JOIN members m ON m.id=a.member_id"
                    " WHERE a.task_id=? AND a.removed_at IS NULL", (task_id,))


REVIEW_CHARS = 12000


def _ask_reviewer(t, crits, secs, job_id, version_id, unmapped=False):
    """組合審核提示（移植舊版：任務、完成標準、對應目標、審核規則、寫作規則、只送負責的段落），經閘道送出。
    明確宣告用到的資料：這次送出的段落。規則裡如果有來自過去模型輸出的內容，也一併宣告，讓閘道檢查原始資料的授權。"""
    import rulebook as rb
    import skills
    from core import provenance
    goals = db.list_goals(t["project_id"], t["stage"])
    gmap = {f"G{i}": g for i, g in enumerate(goals, 1)}
    refs = [r for r in db.split_refs(t["goal_refs"] or "") if r in gmap]
    gtext = "\n".join(f"{r} {gmap[r]['item']}：{gmap[r]['criteria'] or ''}" for r in refs)
    v = db.query("SELECT f.original_name FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id WHERE v.id=?",
                 (version_id,))[0]
    form = rb.form_of_file(v["original_name"] or "") or rb.form_of_task(t["task_type"])
    wrules, _ = rb.applicable(t["project_id"], form, "寫作")
    rrules, _ = rb.applicable(t["project_id"], form, "審核")
    sent, size = [], 0
    for x in secs:
        if size >= REVIEW_CHARS:
            break
        sent.append(x)
        size += len(x["text"])
    content = "\n\n".join(f"【{x['title']}】\n{x['text']}" for x in sent)[:REVIEW_CHARS]
    evidence = None
    mid = jobs.get(job_id)["payload"].get("chat_source") if job_id else None
    if mid:
        from core import chat_review
        extra = jobs.get(job_id)["payload"].get("supplement")
        sent, content = chat_review.excerpts(secs, t, 1500 if extra else 2650)
        if extra:
            slide=chat_review._slide(t["project_id"],extra)
            from core import review_evidence
            if review_evidence.focused(crits):
                sent,content,evidence=review_evidence.bundle(secs,slide["text"],crits)
            else:
                blocks=[dict(title="簡報",text=slide["text"][i:i+450]) for i in range(0,len(slide["text"]),450)]
                _, slide_excerpt=chat_review.excerpts(blocks,t,1150)
                content="【書面報告】\n"+content+"\n【實際簡報 PDF】\n"+slide_excerpt
    prompt = (f"【任務】{t['code'] or ''} {t['name']}（{t['task_type'] or ''}）\n【要做什麼】{t['description'] or ''}\n"
              "【完成標準】\n" + "\n".join(f"- {c['content']}" for c in crits) +
              f"\n【對應的目標】\n{gtext or '（無）'}\n【交付格式】{t['deliverable'] or ''}\n")
    rules_part = ""
    if rrules:
        rules_part += f"\n【組長確認過的審核規則（判斷時要遵守）】\n{rb.rules_text(rrules, with_example=False)}\n"
    rules_part += ("\n【寫作規則（只用來提出風格建議，不影響達到與否的判斷）】\n"
                   + (rb.rules_text(wrules, with_example=False) if wrules else "（沒有，風格建議請輸出空陣列）") + "\n")
    prompt += rules_part + f"\n【組員交回的成果：成果內容】\n{content}\n"
    system, _ = skills.system_for("result-review", project_id=t["project_id"], form=form)
    declared = [f"section:{x['id']}" for x in sent] + [f"call:{c}" for c in provenance.detect(rules_part)["calls"]]
    if mid:
        prompt, declared = chat_review.context(t, mid, prompt, declared, goals, refs, job_id, indexed=evidence is not None)
    from contextlib import nullcontext
    from core import formal
    combined = mid and extra and formal.enabled()
    if combined:
        system += (f"\n本次補件只按標準原順序回覆 {len(crits)} 筆判斷，不要重抄標準或輸出整體說明。"
                   "每筆結果限達到、部分達到、未達到、無法判斷。依據與報告依據各限連續原文60字，"
                   "無證據填空字串。說明限120字，修改建議限80字。不重複列舉。")
        if evidence is not None:
            system=system.replace("依據與報告依據各限連續原文60字，","")
            system+=("\n本次以證據編號取代逐字節錄，優先遵守此規則。涉及簡報時依據填S編號，報告依據填R編號。"
                     "僅報告標準的依據填R編號。無合適證據填空字串。不得把背景或研究目的當作測試結果。"
                     "說明與建議各用一句完整短句，不寫數字，數值由系統依編號引用。摘錄未見不等於全文缺少。")
    choices=None
    if evidence is not None:
        report,deck=evidence
        primary=set()
        for c in crits:
            primary.update(deck if chat_review.needs_slides(c["content"]) else report)
        choices=sorted(primary),sorted(report)
    with formal.supplement_format(len(crits),len(wrules or []),choices) if combined else nullcontext():
        out, mock = gate.send_json("成果審核", prompt, system=system, task="review_submission", job_id=job_id,
                                   names=_people(t["project_id"]), project_id=t["project_id"], sources=declared)
    if combined:
        items=out.get("判斷") if isinstance(out,dict) else None
        if (not isinstance(items,list) or len(items)!=len(crits) or any(
                not isinstance(i,dict) or i.get("結果") not in ("達到","部分達到","未達到","無法判斷")
                or not isinstance(i.get("依據"),str)
                or any(not isinstance(i[k],str) for k in ("標準","報告依據","說明","修改建議") if k in i)
                for i in items)):
            raise RuleViolation("補件審核未完整逐項作答，未採用回覆。")
        if evidence is not None:
            for c, item in zip(crits,items):
                item.pop("標準",None)
                review_evidence.check(c["content"],item,evidence,chat_review.needs_slides(c["content"]))
    return out, mock, wrules


def _save_style(c, review_id, version_id, task_id, raw, wrules, text):
    """風格建議：規則要是這次提供的規則，原文要在成果裡核對得到，核對不到的不列出（沿用舊版規則）。
    風格建議是附加內容，不影響驗收結果。"""
    from agents.review_agent import _style_items
    n = 0
    for it in _style_items(raw, wrules, _normalize(text), []):
        c.execute("INSERT INTO style_suggestions (review_id, version_id, task_id, rule_text, original, suggestion, created_at)"
                  " VALUES (?,?,?,?,?,?,?)", (review_id, version_id, task_id, f"{it['規則']} {it['規則內容']}", it["原文"],
                                              it["建議"] or "依寫作規則修改", db.now()))
        n += 1
    return n


def _match_items(out, crits):
    """把模型的判斷對應回驗收標準：內容相同的優先，其次依順序。對不到的標準記為無法判斷。"""
    raw = [x for x in (out.get("判斷") or []) if isinstance(x, dict)]
    pool = list(raw)
    res = []
    for i, c in enumerate(crits):
        hit = next((x for x in pool if (x.get("標準") or "").strip() == c["content"].strip()), None)
        if hit is None and i < len(raw) and raw[i] in pool:
            hit = raw[i]
        if hit is not None:
            pool.remove(hit)
        r = {k: str(v) for k, v in (hit or {"結果": "無法判斷", "說明": "審核沒有回覆這一項"}).items()}
        if r.get("結果") not in ("達到", "部分達到", "未達到", "無法判斷"):
            r["結果"] = "無法判斷"
        res.append((c, r))
    return res


def _count(items):
    names = ["達到", "部分達到", "未達到", "無法判斷"]
    return [(n, sum(1 for _, r in items if r["結果"] == n)) for n in names if any(r["結果"] == n for _, r in items)]


def _version_set(task_id, vid):
    """這次驗收要用的版本：送審的版本，加上任務其他成果的最新版本。"""
    out = []
    for d in db.query("SELECT d.id FROM deliverables d JOIN deliverable_tasks dt ON dt.deliverable_id=d.id"
                      " WHERE dt.task_id=? AND d.status<>'已取消'", (task_id,)):
        mine = db.query("SELECT id FROM deliverable_versions WHERE id=? AND deliverable_id=?", (vid, d["id"]))
        if mine:
            out.append(vid)
        else:
            latest = db.query("SELECT id FROM deliverable_versions WHERE deliverable_id=? ORDER BY version_no DESC LIMIT 1", (d["id"],))
            if latest:
                out.append(latest[0]["id"])
    return out


def review_detail(job_id):
    """給畫面用：這件工作的審核與核驗結果、逐項判斷、能不能確認。"""
    j = jobs.get(job_id)
    if not j:
        return None
    p = j["payload"]
    t = _task(p["task_id"])
    vid = p["version_id"]
    review = db.query("SELECT * FROM reviews WHERE version_id=? AND reviewer='審核Agent' ORDER BY id DESC LIMIT 1", (vid,))
    items = []
    for c in acceptance.list_criteria(t["id"]):
        r = db.query("SELECT * FROM acceptance_results WHERE criterion_id=? AND version_id=? AND superseded_at IS NULL", (c["id"], vid))
        ri = db.query("SELECT i.* FROM review_items i JOIN reviews rv ON rv.id=i.review_id WHERE rv.version_id=? AND i.criterion_id=?"
                      " ORDER BY i.id DESC LIMIT 1", (vid, c["id"]))
        vf = db.query("SELECT * FROM verifications WHERE review_item_id=? ORDER BY id DESC LIMIT 1", (ri[0]["id"],)) if ri else []
        items.append({"criterion_id": c["id"], "content": c["content"], "strength": c["strength"],
                      "result_id": r[0]["id"] if r else None, "result": r[0]["result"] if r else None,
                      "decided_by": r[0]["decided_by"] if r else None, "suggestion": r[0]["suggestion"] if r else None,
                      "review_result": ri[0]["result"] if ri else None, "explanation": ri[0]["explanation"] if ri else None,
                      "quote": ri[0]["quote"] if ri else None, "verification": vf[0]["result"] if vf else None,
                      "verification_detail": vf[0]["evidence"] if vf else None, "review_item_id": ri[0]["id"] if ri else None})
    from core import marks
    for it in items:
        m = marks.current_mark(review_item_id=it["review_item_id"]) if it["review_item_id"] else None
        it["mark"] = {"mark": m["mark"], "note": m["note"], "adjusted_text": m["adjusted_text"], "at": m["marked_at"]} if m else None
    rid = review[0]["id"] if review else None
    style = []
    for x in db.query("SELECT * FROM style_suggestions WHERE review_id=? ORDER BY id", (rid,)) if rid else []:
        m = marks.current_mark(style_suggestion_id=x["id"])
        style.append({"id": x["id"], "rule": x["rule_text"], "original": x["original"], "suggestion": x["suggestion"],
                      "mark": {"mark": m["mark"], "note": m["note"], "adjusted_text": m["adjusted_text"]} if m else None})
    linked = {r["id"]: f"{r['code'] or ''} {r['name']}".strip() for r in ingest.linked_tasks(vid)}
    sections = [{"id": x["id"], "seq": x["seq"], "title": x["title"], "chars": len(x["text"]), "task_id": x["task_id"],
                 "task": linked.get(x["task_id"]), "mapped_by": x["mapped_by"]} for x in ingest.sections(vid)]
    missed = db.query("SELECT m.id, m.description, m.evidence, m.criterion_id, m.correction_id, m.reported_at,"
                      " r.result AS corrected_to FROM missed_issues m LEFT JOIN acceptance_results r ON r.id=m.correction_id"
                      " WHERE m.version_id=? AND m.task_id=? ORDER BY m.id", (vid, t["id"]))
    returns = db.query("SELECT id, category, note, reply_due, returned_at, closed_at, close_reason FROM task_returns"
                       " WHERE task_id=? ORDER BY id DESC", (t["id"],))
    vset = _version_set(t["id"], vid)
    approval = db.query("SELECT * FROM approvals WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,))
    guide = None
    if p.get("chat_source"):
        from core import chat_review
        guide = chat_review.guidance(vid,t["id"],items)
        if p.get("supplement"):
            guide["supplement"]=p["supplement"]
            comparison=db.query("SELECT result FROM verifications WHERE version_id=? AND check_name='報告與簡報數據'",(vid,))
            guide["comparison"]=comparison[0]["result"] if comparison else None
            for it in items:
                if it["slides"]:
                    it.pop("location",None)
    return {"guide": guide, "job": {k: j[k] for k in ("id", "title", "status", "error", "created_at", "finished_at", "attempts", "max_attempts")},
            "steps": [{k: s[k] for k in ("seq", "name", "status", "detail")} for s in j["steps"]],
            "task": {"id": t["id"], "code": t["code"], "name": t["name"]},
            "mock": bool(review and review[0]["model"] == "mock"), "items": items,
            "blockers": own_blockers(t["id"], vid) if j["status"] == "等待確認" else [],
            "task_blockers": acceptance.completion_blockers(t["id"], vset) if j["status"] == "等待確認" else [],
            "outcome": (j["result"] or {}).get("outcome"),
            "style": style, "sections": sections, "linked_tasks": [{"id": k, "label": v} for k, v in linked.items()],
            "missed": missed, "returns": returns, "cancel_requested": bool(j.get("cancel_requested")),
            "confirmation_id": (db.query("SELECT id FROM confirmations WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,))
                                or [{"id": None}])[0]["id"],
            "approval": approval[0]["status"] if approval else None}


def confirm(job_id, by="組長", corrections=(), complete=True, return_info=None, _from_confirmation=None, _finalize=None):
    """組長確認審核結果。可以先更正個別判斷（要寫理由與依據），再確認正式完成。
    complete=False：不標記完成，改為退回修改（審核結果仍保留），一定要有原因分類，建立正式的退回紀錄。
    順序（D4 下半）：先檢查全部內容（更正、退回原因與回覆期限、更正之後能不能確認），都沒問題才取得決定權，
    取得之後才寫入更正與結果。另一個入口已經決定時，這裡不會改到任何資料。
    退回時，退回紀錄、工作狀態、確認的完成時間在同一個交易寫入。
    _from_confirmation：從統一確認進來時傳入 (確認編號, 租約編號)，決定權已經取得。"""
    from core import confirmations, marks
    j = jobs.get(job_id)
    if not j or j["status"] != "等待確認":
        dec = db.query("SELECT status FROM confirmations WHERE job_id=? AND status<>'待確認' ORDER BY id DESC LIMIT 1", (job_id,))
        if dec and not _from_confirmation:
            raise confirmations.AlreadyDecided(f"這件審核已經從其他入口處理（{dec[0]['status']}），不會再執行。")
        raise RuleViolation("這件工作現在不在等待確認的狀態。")
    p = j["payload"]
    t = _task(p["task_id"])
    if complete and p.get("supplement"):
        from core import chat_review
        chat_review._slide(t["project_id"],p["supplement"])
    if not complete:
        if not (return_info and return_info.get("category")):
            raise RuleViolation("退回要選原因分類（偏題、缺漏、其他），才會留下正式的退回紀錄。")
        marks.validate_return(return_info["category"], return_info.get("note"), return_info.get("reply_due"), t["id"], p["version_id"])
    overrides, seen = {}, set()
    for c in corrections:  # 只檢查，不寫入。同一筆判斷不能在一次更正裡出現兩次
        if c["result_id"] in seen:
            raise RuleViolation(f"判斷 {c['result_id']} 在這次更正裡出現兩次，請合併成一項再送出。")
        seen.add(c["result_id"])
        old = acceptance.validate_correction(c["result_id"], c["result"], c.get("reason"), review_item_id=c.get("review_item_id"),
                                             verification_id=c.get("verification_id"), task_id=t["id"])
        overrides[old["id"]] = {"result": c["result"], "basis_note": c.get("basis_note"), "review_item_id": c.get("review_item_id"),
                                "verification_id": c.get("verification_id"), "decided_by": by}
    vset = _version_set(t["id"], p["version_id"]) if complete else None
    if complete:
        own = own_blockers(t["id"], p["version_id"], overrides)
        if own:
            raise RuleViolation("這份成果還不能確認：" + "".join(own))
    if _from_confirmation:
        conf_id, owner = _from_confirmation
    else:  # 原子地取得決定權：同時從審核畫面、統一確認、對話按下時只有一個會往下執行，沒取得的不會改任何資料
        pend = db.query("SELECT status FROM confirmations WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,))
        if pend and pend[0]["status"] != "待確認":
            raise confirmations.AlreadyDecided(f"這件審核已經從其他入口處理（{pend[0]['status']}），不會再執行。")
        # 更正與退回原因和決定一起存下：中斷後對帳重做時用同一份內容，不會遺漏
        conf_id, owner = confirmations.claim_for_job(job_id, complete, by, extra={"return": return_info if not complete else None,
                                                                                    "corrections": list(corrections)})
    approval = db.query("SELECT * FROM approvals WHERE job_id=? AND status='待確認' ORDER BY id DESC LIMIT 1", (job_id,))
    event = db.query("SELECT id FROM agent_events WHERE job_id=? AND status='待處理' ORDER BY id DESC LIMIT 1", (job_id,))
    remaining, return_id, cid = [], None, None

    class _Changed(Exception):
        pass
    try:
        # 更正、正式驗收或退回紀錄、工作狀態、確認結果在同一個交易寫入，而且先確認自己還持有執行權（租約）
        with transaction() as c:
            if conf_id and owner:
                confirmations.hold(c, conf_id, owner)
            else:
                confirmations.guard(c)
            for x in corrections:
                acceptance.correct_result(x["result_id"], x["result"], by, x.get("reason"), basis_note=x.get("basis_note"),
                                          review_item_id=x.get("review_item_id"), verification_id=x.get("verification_id"),
                                          suggestion=x.get("suggestion"), conn=c)
            if complete:
                own = own_blockers(t["id"], p["version_id"], conn=c)
                if own:
                    raise _Changed("".join(own))
                others = acceptance.completion_blockers(t["id"], vset, conn=c)
                if others:  # 這份成果沒問題，但任務還有其他成果沒完成審核：先確認這份，任務維持未完成
                    outcome, remaining = "已確認這份成果（任務還有其他成果未完成）", others
                else:
                    cid = acceptance.confirm_completion(t["id"], vset, confirmed_by=by, conn=c)
                    outcome = "確認正式完成"
                result = {"outcome": outcome, "completion_id": cid, "remaining": remaining, "return_id": None}
                jobs.set_status(job_id, "完成", result=result, conn=c)
                if owner:  # 從統一確認進來時由確認機制記結果
                    confirmations.finish_for_job(conf_id, owner, result, conn=c)
            else:
                outcome = f"退回修改（{return_info['category']}）"
                return_id, _ = marks.insert_return(c, t["id"], return_info["category"], by, version_id=p["version_id"],
                                                   note=return_info.get("note"), reply_due=return_info.get("reply_due"),
                                                   confirmation_id=conf_id)
                result = {"outcome": outcome, "completion_id": None, "remaining": [], "return_id": return_id}
                jobs.set_status(job_id, "完成", result=result, conn=c)
                if _finalize:
                    _finalize(c, result)
                elif conf_id and owner:
                    confirmations.finish_for_job(conf_id, owner, result, status="拒絕", conn=c)
    except _Changed as e:  # 取得決定權之後資料被其他操作改過：整批取消（更正也不寫入），確認過期並重新建立
        if owner:
            confirmations.finish_for_job(conf_id, owner, error=f"確認時資料已經變動：{e}", status="已過期")
            _rerequest(job_id, t)
        raise RuleViolation(f"這份成果還不能確認：{e}（請重新確認）") from None
    if not complete:
        marks.after_return(t["id"], return_id, return_info["category"], p["version_id"], return_info.get("note"),
                           return_info.get("reply_due"))
    if approval:
        events.decide(approval[0]["id"], complete, by=by, reason=outcome)
    if event:
        events.resolve(event[0]["id"], by=by)
    if remaining:
        events.emit(f"「{t['name']}」還不能正式完成", "任務尚未完成", project_id=t["project_id"], task_id=t["id"], job_id=job_id,
                    needs_action=False, detail="還需要：" + "".join(remaining))
    records.add(t["project_id"], f"組長{outcome}：「{t['name']}」", "Agent執行紀錄", task_id=t["id"], kind="進展",
                source_ref=f"工作 {job_id}", evidence="已核驗", job_id=job_id, recorded_by=by)
    return cid


def _rerequest(job_id, t):
    """確認失效後重新建立這件審核的確認，審核畫面與統一確認都可以再處理。"""
    from core import confirmations
    dname = db.query("SELECT d.name FROM deliverables d WHERE d.id=?", (jobs.get(job_id)["payload"]["deliverable_id"],))[0]["name"]
    confirmations.request("review.confirm", f"確認「{t['name']}」的「{dname}」審核結果", {"job_id": job_id},
                          project_id=t["project_id"], source_entry="審核", job_id=job_id, impact=["正式驗收", "正式進度"],
                          replace_pending=False, emit_event=False)


def own_blockers(task_id, version_id, overrides=None, conn=None):
    """只看這一份成果版本本身的問題：有沒有完成的審核，以及適用於它的必要標準是否有未達成、無法判定或缺少依據。
    overrides：{判斷編號: 更正後的欄位}，用來在寫入更正之前先檢查「更正之後能不能確認」。"""
    overrides = overrides or {}
    out = []
    q = (conn.execute if conn is not None else (lambda sql, a: db.query(sql, a)))
    v = list(q("SELECT deliverable_id FROM deliverable_versions WHERE id=?", (version_id,)))[0]
    if not list(q("SELECT 1 FROM reviews WHERE version_id=? AND status='完成'", (version_id,))):
        out.append("這個版本還沒有完成的審核。")
    from core.tx import transaction as _tx
    with _tx(conn=conn) as c:
        for cr in c.execute("SELECT * FROM acceptance_criteria WHERE task_id=? AND removed_at IS NULL AND strength IN ('硬性','待確認')"
                            " AND (deliverable_id IS NULL OR deliverable_id=?) ORDER BY position", (task_id, v["deliverable_id"])):
            r = c.execute("SELECT * FROM acceptance_results WHERE criterion_id=? AND version_id=? AND superseded_at IS NULL",
                          (cr["id"], version_id)).fetchone()
            if r and r["id"] in overrides:
                r = {**dict(r), **overrides[r["id"]]}
            label = f"第 {cr['position']} 項標準"
            if r and r["result"] in ("未達成", "無法判定"):
                out.append(f"{label}判定為「{r['result']}」。")
            elif cr["deliverable_id"] and (not r or r["result"] != "已達成"):
                out.append(f"{label}還沒有判斷。")
            elif r and r["result"] == "已達成" and not acceptance._has_evidence(c, dict(r)):
                out.append(f"{label}判定已達成，但缺少獨立核驗的依據。")
    return out


def retry(job_id, by="組長"):
    j = jobs.get(job_id)
    if not j or j["status"] != "失敗":
        raise RuleViolation("只有失敗的工作可以重試。")
    if j["attempts"] >= j["max_attempts"]:
        raise RuleViolation("這件工作的重試次數已經用完，請重新送審。")
    jobs.set_status(job_id, "待執行")
    return run_job(job_id)


def requeue(job_id, by="組長"):
    """網頁用：失敗的工作放回佇列，由 worker 執行。"""
    j = jobs.get(job_id)
    if not j or j["status"] != "失敗":
        raise RuleViolation("只有失敗的工作可以重試。")
    if j["attempts"] >= j["max_attempts"]:
        raise RuleViolation("這件工作的重試次數已經用完，請重新送審。")
    jobs.set_status(job_id, "待執行")
    return jobs.get(job_id)


def _review_check(p):
    j = jobs.get(p["job_id"])
    if not j or j["status"] != "等待確認":
        from core.tx import StaleWrite
        raise StaleWrite("這件審核工作已經不在等待確認的狀態。")


def _review_exec(p, by):
    """從統一確認核准：不更正任何判斷，直接確認（有未達成的標準會被規則擋下）。要更正請在審核結果畫面處理。
    決定權與結果紀錄由確認機制處理。"""
    from core import confirmations
    conf = db.query("SELECT id FROM confirmations WHERE job_id=? AND status='核准' ORDER BY id DESC LIMIT 1", (p["job_id"],))
    stored = confirmations.decision_extra(conf[0]["id"]).get("corrections") if conf else None  # 審核畫面確認時一起存下的更正
    cid = confirm(p["job_id"], by=by, corrections=stored or (), _from_confirmation=(None, None))
    return {"completion_id": cid, "outcome": jobs.get(p["job_id"])["result"]["outcome"]}


def _review_validate_reject(p, extra):
    from core import marks
    ret = (extra or {}).get("return") or {}
    if ret.get("category") not in ("偏題", "缺漏", "其他"):
        raise RuleViolation("從確認入口退回審核結果，一樣要選原因分類（偏題、缺漏、其他），才會留下正式的退回紀錄。")
    j = jobs.get(p["job_id"])
    marks.validate_return(ret["category"], ret.get("note"), ret.get("reply_due"), j["payload"]["task_id"] if j else None,
                          j["payload"]["version_id"] if j else None)


def _review_reject(p, by, extra, finalize):
    """從統一確認退回：退回紀錄、工作狀態、確認完成時間在同一個交易寫入。對帳重做時退回紀錄不會重複（對應確認編號）。"""
    conf = db.query("SELECT id FROM confirmations WHERE job_id=? AND status='拒絕' ORDER BY id DESC LIMIT 1", (p["job_id"],))
    j = jobs.get(p["job_id"])
    if j and j["status"] == "完成":  # 退回已經寫入（交易已完成），只補記
        finalize(None, {"recovered": True, "return_id": (j["result"] or {}).get("return_id")})
        return
    confirm(p["job_id"], by=by, complete=False, return_info=extra["return"], corrections=extra.get("corrections") or (),
            _from_confirmation=(conf[0]["id"] if conf else None, None), _finalize=finalize)


def _review_reject_done(p, row):
    return bool(db.query("SELECT 1 FROM task_returns WHERE confirmation_id=?", (row["id"],)))


def _review_done(p, row):
    j = jobs.get(p["job_id"])
    return bool(j) and j["status"] == "完成"


def _register():
    from core import confirmations, worker
    worker.register(JOB_KIND, _handle, resumable=True)
    confirmations.register("review.confirm", label="確認審核結果", check=_review_check, execute=_review_exec,
                           reject=_review_reject, validate_reject=_review_validate_reject, done=_review_done, idempotent=True,
                           reject_done=_review_reject_done,
                           alternatives=["在審核結果畫面更正個別判斷後再確認", "在審核結果畫面退回修改並選擇原因"])


_register()
