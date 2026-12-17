"""開發測試用的假模型。只有在 .env 設定 LLM_MOCK=1 時才會使用，平常不會用到。"""
import json


def _mock_chat(prompt):
    """模擬對話：依訊息裡的關鍵詞選動作（真的模型會依情境判斷）。回覆會被標成模擬回覆。"""
    import re as _re
    # The leader alias can be redacted. Never scan the tool catalogue as user input.
    parts = _re.split(r"(?m)^【(?:組長|⟦P[0-9]+-[0-9a-f]{4}⟧)的訊息】\n",prompt)
    msg = parts[-1].strip() if len(parts)>1 else ""
    labels = _re.findall(r"［([^］]+)］", prompt.split("【可以使用的動作】")[0])
    acts = []
    edit=_re.fullmatch(r"(?:請)?(?:把|將)?\s*([GT]\d+)\s*(?:的)?(目標|任務|負責人)?(?:名稱)?(?:改成|改為|改派給|交給)「([^」]+)」[。]?",msg)
    if edit:
        field=edit[2] or ("目標" if edit[1][0]=="G" else "負責人" if "交給" in msg or "改派給" in msg else "任務")
        acts.append({"工具":"修改草案","參數":{"欄位":field,"代號":edit[1],"新值":edit[3]}})
    if _re.fullmatch(r"(?:請|請幫我|幫我)?(?:做一次|進行)?(?:專題|整體|專題整體)健檢[。！]?",msg):
        acts.append({"工具":"綜合檢查","參數":{}})
    for phrase,kind in (("檢查題目","題目檢查"),("安排工作順序","資源風險分析")):
        if phrase in msg:
            acts.append({"工具":"專業委派","參數":{"能力":kind}})
    rules = [("確認目標", "確認目標"), ("確認分工", "確認分工"), ("產生目標", "產生目標"), ("重新產生目標", "產生目標"),
             ("規劃分工", "規劃分工"), ("題目建議", "產生題目建議"), ("任務包", "任務包"), ("進度", "檢查進度"), ("指標", "成效指標")]
    for key, tool in rules:
        if not edit and key in msg and not any(a["工具"] == tool for a in acts):
            acts.append({"工具": tool, "參數": {}})
    m = _re.search(r"題目(?:定為|改成|訂為)「([^」]+)」", msg)
    if m:
        acts.append({"工具": "定案題目", "參數": {"題目": m.group(1), "說明": ""}})
    if "組員" in msg and "問" in msg:
        reply = "這是組員的問題。我的分析：先確認他卡住的是哪一步，再提供對應的完成標準。可以參考的回覆：「你可以先照任務包的完成標準做第一項，有不清楚的地方我們一起看。」我不會直接聯絡組員。"
    elif labels:
        reply = f"依課程資料［{labels[0]}］整理：請參考這一段的要求。"
    else:
        reply = "我看過目前的專題狀態了。需要我做什麼可以直接說。"
    if acts:
        reply += "我會處理：" + "、".join(a["工具"] for a in acts) + "。要定案的部分需要你按確認。"
    return json.dumps({"回覆": reply, "動作": acts}, ensure_ascii=False)


STREAM_MARK = "===動作==="


def mock_stream_text(task, prompt):
    """模擬串流的完整文字。對話是「回覆文字、分隔行、動作 JSON」，和真的模型被要求的格式相同。"""
    if task == "chat_stream":
        data = json.loads(_mock_chat(prompt))
        return data["回覆"] + "\n" + STREAM_MARK + "\n" + json.dumps(data["動作"], ensure_ascii=False)
    return mock_reply(task, prompt)


def _mock_polish(prompt):
    """模擬風格潤飾：在成果內容裡找口語用詞，提出取代。內容含「測試捏造」時，故意提出一處帶新數字的修改（給防捏造檢查測試）。"""
    import re as _re
    body = prompt.split("【成果內容】", 1)[-1]
    edits = []
    for word, better in (("很多", "多項"), ("我們", "本組"), ("超級", "相當")):
        m = _re.search(word + r"[^。，\n]{0,2}", body)
        if m:  # 原文只取用詞和後面兩個字，不同的修改不會重疊
            seg = m.group(0)
            edits.append({"方式": "取代", "原文": seg, "修改後": seg.replace(word, better, 1), "依據": f"寫作規則：避免口語用詞「{word}」"})
    if "測試捏造" in body:
        edits.append({"方式": "取代", "原文": "測試捏造", "修改後": "準確率達 99.9%", "依據": "補上結果"})
    return json.dumps({"修改": edits[:5], "說明": "（模擬）依寫作規則提出的用詞修改"}, ensure_ascii=False)


def mock_reply(task, prompt):
    if task in ("blind_0","blind_1"):
        return json.dumps({"結論":"支持" if task=="blind_0" else "質疑","理由":"模擬分歧，請核對原文","原文":prompt[:30]},ensure_ascii=False)
    if task=="resource_advice":
        return "模擬建議，先核對前置任務與未填的截止日，再安排並行工作。"
    if task == "chat":
        return _mock_chat(prompt)
    if task == "polish":
        return _mock_polish(prompt)
    if task == "chat_summary":
        return json.dumps({"摘要": "（模擬摘要）較早的對話討論了題目與目標，尚有分工待確認。"}, ensure_ascii=False)
    if task == "set_goals":
        has_rubric = "【評分標準】\n（無）" not in prompt
        src = "老師評分標準" if has_rubric else "Agent建議"
        has_fb = "【老師對期中的回饋】" in prompt and "【老師對期中的回饋】\n（無）" not in prompt
        return json.dumps(
            {
                "理解摘要": "這份作業要設計一個 AI Agent 計劃書，說明要解決的問題、功能、互動流程、資料工具、例外處理與評估指標。重點在於說明設計理由，而不只是列出功能。",
                "待確認問題": [{"問題": "老師有沒有規定頁數或字數上限？", "選項": ["有，我會補上規定", "沒有規定"]},
                                 {"問題": "老師有沒有給期中回饋？", "選項": ["有，我會補上內容", "沒有"]}],
                "目標": [
                    {"項目": "說明 Agent 名稱、服務對象與要解決的問題", "驗收標準": "清楚交代問題情境與設計動機，並與服務對象的實際困難連結", "來源": src, "依據": "題目第一點"},
                    {"項目": "說明目標與主要功能（soul）", "驗收標準": "提出核心原則，且每項功能都能對應到要解決的問題", "來源": src, "依據": "題目第二點"},
                    {"項目": "提出 3 至 5 項評估指標", "驗收標準": "每項指標都有可計算的方式，並說明衡量目的", "來源": src, "依據": "題目第六點"},
                ]
                + ([{"項目": "依老師回饋，每個實驗以 5 個隨機種子重複", "驗收標準": "報告列出平均值與標準差", "來源": "老師回饋", "依據": "老師回饋第 1 點"}] if has_fb else []),
            },
            ensure_ascii=False,
        )
    if task == "split_tasks":
        def t(name, line, phase, typ, goals, load):
            return {"名稱": name, "負責線": line, "階段": phase, "類型": typ, "對應目標": list(goals),
                    "要做什麼": f"完成「{name}」。", "完成標準": [f"{name}的內容對應到目標 {'、'.join(goals)}", "所有引用都附上出處"],
                    "交付格式": "共編文件中的對應章節", "工作量": load,
                    "給AI的提示": f"你是專題小組的成員，要完成「{name}」。請不要編造文獻與數據，不確定的地方請標註。"}
        p1, p2, p3 = "實驗與資料", "分析與撰寫", "簡報與發表"
        return json.dumps({"拆分說明": "分成三個階段，每條線從實驗一路做到撰寫與報告。",
                           "階段": [{"名稱": p1, "說明": "完成所有實驗與資料整理"}, {"名稱": p2, "說明": "分析結果並撰寫各章節"},
                                    {"名稱": p3, "說明": "製作簡報並準備報告"}],
                           "負責線": [{"名稱": "模型比較", "說明": "主要模型的訓練與比較"}, {"名稱": "外部驗證", "說明": "外部資料驗證"},
                                     {"名稱": "文獻與緒論", "說明": "文獻探討與緒論"}, {"名稱": "系統原型", "說明": "原型系統與展示"}],
                           "任務": [t("多種子模型訓練", "模型比較", p1, "模型訓練", ["G1"], "中"),
                                    t("撰寫模型比較章節", "模型比較", p2, "文件撰寫", ["G1"], "中"),
                                    t("報告實驗結果", "模型比較", p3, "簡報製作", ["G1"], "輕"),
                                    t("外部資料驗證", "外部驗證", p1, "模型訓練", ["G2"], "中"),
                                    t("撰寫外部驗證章節", "外部驗證", p2, "文件撰寫", ["G2"], "中"),
                                    t("報告外部驗證", "外部驗證", p3, "簡報製作", ["G2"], "輕"),
                                    t("文獻蒐集", "文獻與緒論", p1, "文獻整理", ["G1"], "中"),
                                    t("撰寫文獻與緒論", "文獻與緒論", p2, "文件撰寫", ["G1"], "中"),
                                    t("原型系統開發", "系統原型", p1, "系統開發", ["G2"], "重"),
                                    t("系統測試與說明", "系統原型", p2, "文件撰寫", ["G2"], "中")]}, ensure_ascii=False)
    if task == "check_goals":
        return json.dumps({"可能漏掉的要求": [{"要求": "中英文摘要", "原文": "300 至 500 字，單一段落", "出處": "範本 摘要",
                                          "建議目標": "撰寫中英文摘要與關鍵詞", "建議驗收標準": "中文摘要 300 至 500 字單一段落，關鍵詞 3 至 5 個"}],
                           "驗收標準與原文不符": [{"目標": "G2", "問題": "原文要求至少 8 篇文獻，目標寫 5 篇", "原文": "至少引用 8 篇文獻", "出處": "範本 文獻探討",
                                                     "建議驗收標準": "引用至少 8 篇文獻並列出參考文獻"}],
                           "來源或依據有疑慮": [{"目標": "G1", "問題": "依據是老師口頭說明，來源卻是 Agent建議", "建議來源": "老師要求"},
                                        {"目標": "G2", "問題": "驗收標準的細節來自範本，依據沒有列出範本", "建議依據": "範本.txt"}],
                           "文件之間說法不同": [{"事項": "期末報告繳交日期", "原文A": "期末報告改為 12/18 前繳交", "出處A": "公告_期末報告繳交方式更新.txt（學習平台，2026-12-09）",
                                                "原文B": "12/18 上台報告 15 分鐘", "出處B": "老師口頭說明（老師口頭說明，2026-12-01）", "影響的目標": "G3"}] if "學習平台" in prompt else [],
                           "整體說明": "大部分要求都有涵蓋，漏掉摘要，文獻數量與原文不符。"}, ensure_ascii=False)
    if task == "review_submission":
        import re as _re
        crit = _re.findall(r"^- (.+)$", prompt.split("【對應的目標】")[0], _re.M)
        body = prompt.split("】\n", 1)[-1]
        _lines = [ln.strip() for ln in prompt.split("【組員交回的成果", 1)[-1].splitlines()[1:]
                  if ln.strip() and not ln.strip().startswith("【")]  # 段落標題不是內容，模擬的依據取第一段內容
        snippet = (_lines[0] if _lines else "")[:40]  # 模擬的依據：取成果的第一段（真的模型會引用相關段落）
        res = ["達到", "部分達到", "未達到"]
        style = []
        rule = _re.search(r"^(R\d+)【", prompt.split("【寫作規則", 1)[1], _re.M) if "【寫作規則" in prompt else None
        if rule:
            pieces = [max(_re.split(r"【[^】]*】|\[[^\]]*\]", ln), key=len).strip()
                      for ln in prompt.split("【組員交回的成果", 1)[-1].splitlines()[1:]]
            sample = [x for x in pieces if len(x) >= 10]
            if sample:
                style = [{"規則": rule.group(1), "原文": sample[0][:30], "建議": "依寫作規則改寫這一句"}]
        return json.dumps({"風格建議": style, "判斷": [{"標準": c, "結果": res[i % 3], "依據": snippet if i % 3 != 2 else "",
                                    "說明": "模擬的判斷", "修改建議": "" if i % 3 == 0 else f"請補上「{c[:15]}」的內容"}
                                   for i, c in enumerate(crit)],
                           "整體說明": "大致完成，還有部分標準沒有達到。"}, ensure_ascii=False)
    if task == "revise_submission":
        import re as _re
        crit = _re.findall(r"^- 標準：(.+)$", prompt, _re.M)
        body = prompt.split("【組員交回的成果", 1)[1].split("【可以引用的專題資料】")[0]
        lines = [ln.strip() for ln in body.splitlines()[1:] if len(ln.strip()) >= 8 and not ln.strip().startswith("【")]
        pool = prompt.split("【可以引用的專題資料】", 1)[1]
        src = _re.search(r"【來源：(.+?)】\n(.*?)(\d+\.\d+)", pool, _re.S)
        edits = []
        if lines:
            edits.append({"標準": crit[0] if crit else "", "方式": "取代", "段落": "", "原文": lines[0][:15],
                          "修改後": lines[0][:15] + "（補充說明）", "來源": [], "說明": "模擬的改寫"})
        if lines and src:
            q = (src.group(2) + src.group(3))[-30:]
            edits.append({"標準": crit[-1] if crit else "", "方式": "插在後面", "段落": "", "原文": lines[0][:15],
                          "修改後": f"根據實驗結果，數值為 {src.group(3)}。", "來源": [{"檔案": src.group(1), "原文": q}],
                          "說明": "引用組員的實驗輸出"})
        if lines:
            edits.append({"標準": crit[-1] if crit else "", "方式": "插在後面", "段落": "", "原文": lines[-1][:15],
                          "修改後": "模型準確率達到 0.9999。", "來源": [], "說明": "模擬一個沒有來源的數字"})
        return json.dumps({"修改": edits, "整體說明": "模擬的修改"}, ensure_ascii=False)
    if task == "discussion_extract":
        body = prompt.split("】", 1)[1] if "】" in prompt else prompt
        lines = [ln.strip("-*# 　").strip() for ln in body.splitlines() if "老師" in ln and len(ln.strip()) >= 10]
        items = [{"內容": f"依老師要求：{ln[:30]}", "原文": ln[:50], "類別": "作業要求", "判斷依據": "句子裡寫了老師",
                  "確定程度": "明確" if i % 2 == 0 else "推測"} for i, ln in enumerate(lines[:4])]
        items.append({"內容": "模擬一條原文核對不到的", "原文": "這句話不在文件裡面喔喔喔", "類別": "作業要求", "判斷依據": "測試"})
        return json.dumps({"老師要求": items, "說明": "其餘是研究證據與分工建議"}, ensure_ascii=False)
    if task == "topic_suggest":
        adj = "（依意見調整）" if "【組長的意見" in prompt else ""
        return json.dumps({"候選題目": [
            {"題目": f"零售業會員制的供應鏈策略分析{adj}", "說明": "以一家量販店為個案，分析會員制如何影響採購與庫存",
             "理由": "公開資料多，容易涵蓋評分標準", "對應": ["個案公司分析", "供應鏈策略"], "可能的難處": ["內部庫存數據不公開，只能用年報"]},
            {"題目": "電商物流的最後一哩路", "說明": "比較兩家電商的配送方式", "理由": "貼近生活，簡報好呈現",
             "對應": ["物流管理"], "可能的難處": ["比較的指標要先定義清楚"]},
            {"題目": "半導體供應鏈的風險管理", "說明": "分析斷鏈風險與因應", "理由": "時事性高",
             "對應": ["風險管理"], "可能的難處": ["專業名詞多，需要時間理解"]}],
            "需要組長確認的事": ["老師是否限定產業？"], "整體說明": "依意見改成零售業為主" if adj else "提出三個不同產業的方向"},
            ensure_ascii=False)
    if task == "topic_check":
        return json.dumps({"可以涵蓋": [{"標準": "個案公司分析", "說明": "題目本身就是個案分析"}],
                           "可能較難": [{"標準": "量化分析", "原因": "題目說明沒有提到資料來源", "建議": "先確認年報或產業報告有哪些數字"}],
                           "整體說明": "大致符合要求，量化資料要先確認"}, ensure_ascii=False)
    if task == "style_learn":
        import re as _re
        mm = _re.search(r"【這次的資料】(\S+)", prompt)
        mode = mm.group(1) if mm else ""

        def after(marker):
            body = prompt.split(marker, 1)[1] if marker in prompt else ""
            return next((ln.strip() for ln in body.splitlines() if len(ln.strip()) >= 10 and not ln.strip().startswith("【")), "")
        rules = []
        if mode == "範例報告":
            m = _re.search(r"【範例報告：(.+?)】", prompt)
            name = m.group(1) if m else ""
            rules = [{"內容": "段落開頭先寫結論，再說明原因", "類別": "寫作", "建議層": "個人", "適用形式": "書面報告",
                      "例句": after(m.group(0))[:40] if m else "", "例句出處": name, "理由": "範例報告的段落多半先下結論", "可能衝突": []},
                     {"內容": "每個數字都附上資料來源", "類別": "寫作", "建議層": "個人", "適用形式": "全部",
                      "例句": "這句話不存在於任何報告裡面", "例句出處": name, "理由": "模擬一條例句核對不到的規則"}]
        elif mode == "修改比對":
            name = _re.search(r"【修改版：(.+?)】", prompt)
            ex, before = _re.search(r"修改後：(.+)", prompt), _re.search(r"修改前：(.+)", prompt)
            rules = [{"內容": "不使用分號，改用逗號或句號", "類別": "寫作", "建議層": "個人", "適用形式": "全部",
                      "例句": ex.group(1).strip()[:40] if ex else "", "例句出處": name.group(1) if name else "",
                      "修改前": before.group(1).strip()[:40] if before else "", "理由": "修改版把分號都改掉了，和課程無關，建議放個人規則"}]
        elif mode == "老師回饋":
            m = _re.search(r"【老師回饋：(.+?)（.+?】", prompt)
            rules = [{"內容": "引用格式統一使用 APA 第七版", "類別": "寫作", "建議層": "老師", "適用形式": "書面報告",
                      "例句": after(m.group(0))[:40] if m else "", "例句出處": m.group(1) if m else "",
                      "理由": "來自老師回饋，這位老師的其他課也適用"}]
        elif mode == "審核標記":
            ex = _re.search(r"理由：(.+)", prompt)
            rules = [{"內容": "附錄的程式不算正文，不要求附說明", "類別": "審核", "建議層": "專題", "適用形式": "全部",
                      "例句": ex.group(1).strip()[:40] if ex else "", "例句出處": "組長的理由", "理由": "組長標了誤判，理由說明這是附錄"}]
        return json.dumps({"規則": rules, "整體說明": "模擬的歸納"}, ensure_ascii=False)
    if task == "style_conflicts":
        import re as _re
        ids = _re.findall(r"^R(\d+)【", prompt, _re.M)
        return json.dumps({"衝突": [{"規則A": f"R{ids[0]}", "規則B": f"R{ids[1]}", "說明": "模擬的衝突"}] if len(ids) >= 2 else []},
                          ensure_ascii=False)
    if task == "code_template":
        return "```python\n# TODO：讀取資料\n```\n\n**執行說明**：在 Colab 依序執行每個儲存格。"
    return "（模擬回覆）"
