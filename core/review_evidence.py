"""Evidence windows for report + slides. Only locate and check, never decide completion."""
import re
import unicodedata

RESULT = re.compile(r"實驗|結果|測試|效能|性能|成效|指標|評估|驗證|比較|表現|結果分析|results?|performance|evaluation",re.I)
METRIC = re.compile(r"準確|正確率|精確|敏感度|特異度|召回|延遲|耗時|吞吐|誤差|成功率|通過率|反應時間|accuracy|precision|recall|auc|f1|latency|rmse|mae|fps|毫秒|推論時間",re.I)
SYSTEM = re.compile(r"系統|原型|服務|網頁|介面|推論|部署|預測|應用程式|system|prototype|inference",re.I)
BG = re.compile(r"發生率|盛行率|死亡率|背景|文獻回顧|研究動機|流行病學|incidence|prevalence|background|mortality",re.I)
GOAL = re.compile(r"預期|預計|期望|未來|研究目的|研究目標|應達|預設|假設|計畫將|expected|we aim",re.I)
NUMBER = re.compile(r"(?<![a-zA-Z0-9.])[-+−]?\d+(?:[.,]\d+)*%?")
MISSING = re.compile(r"缺少|缺乏|缺漏|未提|未見|未明|未包|未呈|未說|未描|未列|沒有|未展示|未提供|找不到|未涵蓋|未顯示|無實驗|未詳|未交代")
def norm(s):
    return unicodedata.normalize("NFKC",s or "")

def focused(criteria):
    return any(empirical_target(c["content"]) for c in criteria)

EXTERNAL = re.compile(
    r"先前研究|過去研究|既有研究|其他研究|前人|他人研究|相關研究|文獻|引用自|根據.{0,15}(?:報告|統計)|"
    r"他組|別組|範例|示例|模板|範本|預估|預測目標|假設值|模擬示意|"
    r"\bet al\.?|\b(?:previous|prior|other|published) (?:studies|work|research)|literature|example|"
    r"[\[(（](?:19|20)\d\d[)）\]]|\[\d+(?:[-, ]\d+)*\]",re.I)
METRICS = tuple(re.compile(p,re.I) for p in (
    r"準確率|正確率|accuracy",r"精確率|precision",r"召回率|敏感度|recall|sensitivity",
    r"特異度|specificity",r"auc",r"f1(?:[- ]score)?",r"延遲|反應時間|推論時間|回應時間|latency|response time",
    r"吞吐|throughput",r"均方根誤差|rmse",r"平均絕對誤差|\bmae\b",r"可用性量表|\bsus\b",
    r"成功率|success rate",r"通過率|pass rate"))
MODEL = re.compile(r"(?<![a-z0-9])[a-z]{2,}[-_]?[a-z]?\d+(?:[.-]\d+)*(?![a-z0-9])",re.I)

def empirical_target(text):
    return bool(RESULT.search(text) or METRIC.search(text) or any(m.search(text) for m in METRICS))


def excluded(text):
    return bool(BG.search(text) or GOAL.search(text) or EXTERNAL.search(text))

def supports(criterion, row, line, *, rank_only=False):
    """A located quote is necessary, not sufficient evidence for a measurement."""
    if not relevant(line) or excluded(row.get("title") or ""):
        return False
    if re.search("系統|原型|system|prototype",criterion,re.I) and not SYSTEM.search(line):
        return False
    if re.search("效能|性能|performance",criterion,re.I) and not METRIC.search(line):
        return False
    if any(m.search(criterion) and not m.search(line) for m in METRICS):
        return False
    def names(t):
        return {re.sub(r"[-_ ]","",m.lower()) for m in MODEL.findall(norm(t)) if not re.fullmatch("f1",m,re.I)}
    if not names(criterion)<=names(line):
        return False
    # A model can quote just the last clause of "previous studies report ...".
    if rank_only:
        return True
    occurrences=[s for s in re.split(r"(?<=[。！？!?])|\n",row.get("text","")) if line in s]
    return bool(occurrences) and not any(excluded(s) for s in occurrences)


def guard_quote(criterion,item,sections):
    if not empirical_target(criterion):
        return
    quote=re.sub(r"^【段\s*\d+】\s*","",item.get("依據","")).strip()
    matches=[s for s in sections if quote and quote in s["text"]]
    if not matches or not all(supports(criterion,s,quote) for s in matches):
        item.update(結果="無法判斷",依據="",說明="未找到可核對且符合此項標準的本組成果原文，請核對相關結果段落。",修改建議="")
    elif any(EXTERNAL.search(s) or BG.search(s) or any(n not in NUMBER.findall(norm(quote)) for n in NUMBER.findall(norm(s)))
             for s in (item.get("說明",""),item.get("修改建議",""))):
        item.update(結果="無法判斷",說明="判斷或建議引用了其他來源或引文未支持的數字，請核對原文。",修改建議="")
    elif MISSING.search(item.get("說明","")+item.get("修改建議","")):
        item.update(結果="無法判斷",說明="原文有相關結果，摘錄不足以判定是否缺漏。",修改建議="")


def relevant(text):
    if excluded(text):
        return False
    numeric=bool(NUMBER.search(norm(text)))
    if re.search(r"第\s*\d+\s*[章節]|目錄|表目次|圖目次|參考文獻|\.{3,}",text):
        return False
    return bool(((METRIC.search(text) or any(m.search(text) for m in METRICS)) and numeric) or
                (RESULT.search(text) and (numeric or re.search("達到|改善|優於|降低|提升|失敗|通過|顯示",text))))

def units(body):
    # No head/tail concatenation, never split a decimal or truncate a long line.
    for line in re.split(r"(?<=[。！？!?；;])|(?<=\.)\s+(?=[A-Z])|[\r\n]+",body):
        line=line.strip()
        if len(line)>210:
            yield from (x.strip() for x in re.split(r"(?<=[，、])|(?<=,)\s+",line) if 6<=len(x.strip())<=210)
        elif len(line)>=6:
            yield line

def select(rows,criteria,prefix,limit):
    terms=set(re.findall(r"[\u4e00-\u9fff]{2,4}|[a-zA-Z]{3,}"," ".join(c["content"] for c in criteria)))
    ranked=[]
    seen=set()
    for row in rows:
        for line in units(row["text"]):
            if line in seen or excluded(line) or excluded(row.get("title") or ""):
                continue
            seen.add(line)
            score=(10*relevant(line)+5*bool(METRIC.search(line))+3*bool(RESULT.search(line))
                   +3*bool(SYSTEM.search(line))+sum(w in line for w in terms))
            if score and any(supports(c["content"],row,line,rank_only=True) for c in criteria if empirical_target(c["content"])):
                score+=25
            if score:
                ranked.append((score,row,line))
    ranked.sort(key=lambda x:-x[0])
    # Keep a system-specific measurement even when several model tables score higher.
    system=next((i for i,(_,_,s) in enumerate(ranked) if SYSTEM.search(s) and relevant(s)),None)
    if system is not None:
        ranked.insert(1 if system else 0,ranked.pop(system))
    result={}
    lines=[]
    for _,row,line in ranked:
        key=prefix+str(len(lines)+1)
        entry=f"【{key}】{line}"
        if len(entry)>limit:
            continue
        result[key]=(row,line)
        lines.append(entry)
        limit-=len(entry)+1
        if len(lines)>=12:
            break
    return result,"\n".join(lines) or "沒有可定位的相關句子，不可據此推定缺失。"

def bundle(sections,slides,crits):
    report,rt=select(sections,crits,"R",1500)
    deck,st=select([dict(seq=i,text=x) for i,x in enumerate(slides.splitlines(),1)],crits,"S",1150)
    sent=list({r["id"]:r for r,_ in report.values()}.values())
    return sent,"【書面報告】\n"+rt+"\n【實際簡報 PDF】\n"+st,(report,deck)

def _resolve(key,choices):
    key=(key or "").strip()
    if key in choices:
        return choices[key]
    return next((v for v in choices.values() if v[1]==key),None)

def check(criterion,item,evidence,slides):
    report,deck=evidence
    primary=_resolve(item.get("依據"),deck if slides else report)
    other=_resolve(item.get("報告依據"),report) if slides and re.search("報告|書面|論文",criterion) else None
    required=[primary]
    if slides and re.search("報告|書面|論文",criterion):
        required.append(other)
    item["依據"]=primary[1] if primary else ""
    item["報告依據"]=other[1] if other else ""
    why=item.get("說明","")
    tip=item.get("修改建議","")
    lines=[v[1] for v in required if v]
    empirical=empirical_target(criterion)
    missing=any(not v or (empirical and not supports(criterion,*v)) for v in required)
    if empirical and other and not supports(criterion,*other):
        item["報告依據"]=""
    if re.search("系統|原型",criterion) and not any(SYSTEM.search(x) for x in lines):
        missing=True
    if "效能" in criterion and not any(METRIC.search(x) for x in lines):
        missing=True
    # An excerpt cannot prove absence. Don't publish contradictory prose, stray
    # model numbers or a suggestion ending at the generation boundary.
    bad=(missing or not why.strip() or MISSING.search(why+tip) or BG.search(why+tip) or EXTERNAL.search(why+tip)
         or len(why)>=120 or len(tip)>=80 or bool(re.search(r"[\d.，、：與及和的為是至]$",why.strip()))
         or bool(re.search(r"[\d.，、：與及和的為是至]$",tip.strip()))
         or any(NUMBER.search(norm(s)) for s in (why,tip)))
    if bad:
        item["結果"]="無法判斷"
        item["說明"]="摘錄不足以支持原判斷，不能推定成果缺漏。"
        item["修改建議"]=""
    if not primary or (empirical and not supports(criterion,*primary)):
        item["依據"]=""
    # Recovery only supplies a verifiable candidate. It cannot upgrade a verdict.
    if not item["依據"] and empirical and item["結果"]=="無法判斷":
        choices=deck if slides else report
        found=next(((r,s) for r,s in choices.values() if supports(criterion,r,s) and METRIC.search(s)
                    and (not re.search("系統|原型",criterion) or SYSTEM.search(s))),None)
        if found:
            item["依據"]=found[1]
            item["說明"]+=" 引文由程式另行定位，只是候選證據。"
    references=[]
    for name,choices in ([("報告",report),("簡報",deck)] if slides else [("報告",report)]):
        found=next(((r,s) for r,s in choices.values() if empirical and supports(criterion,r,s) and s!=item["依據"]),None)
        if found and item["結果"]=="無法判斷":
            r,s=found
            pos="段" if name=="報告" else "擷取行"
            references.append(f"{name}第{r['seq']}{pos}候選原文「{s}」")
    if item["結果"]=="無法判斷":
        item["說明"]+=" 請核對標準所需的結果及其適用範圍。"+" ".join(references)
    elif primary:
        item["說明"]+=(" 簡報擷取行 " if slides else " 報告段落 ")+str(primary[0]["seq"])
