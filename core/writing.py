"""Resolve writing requests to user preferences or a specific project deliverable."""
import re
import db
from core.tx import RuleViolation

TEMPLATE = re.compile(r"範本|模板|範例|示例|樣板|template|example", re.I)
POLISH = re.compile(r"潤飾|潤稿|修飾文句|改寫|修潤|優化文句|修正文句")
STYLE = re.compile(r"寫作風格|文風|寫作習慣|寫作特色|行文風格")
SAVE = re.compile(r"記住|記下|記錄|紀錄|記憶|儲存|保存|記入|加入|寫入|設定|新增|記得")
PREF = re.compile(r"寫作偏好|撰寫偏好|行文偏好|文體偏好|用詞偏好|寫作習慣|潤飾偏好|偏好.{0,8}(寫作|潤飾)")
NEG = re.compile(r"(?:不(?:要|用|需)|勿|別|暫不|先不|無須|取消|禁止).{0,5}(?:記住|保存|記錄|寫入|儲存|潤飾|改寫|學習|分析|執行)")
BULLET = re.compile(r"^\s*(?:[-*•]|[（(]?[0-9一二三四五六七八九十]+[.．、)）])\s*")
PARTS = ("研究結論","研究限制","研究方法","研究結果","實驗結果","研究動機","研究背景","文獻探討","未來展望","結論","摘要","前言","討論","緒論")
PREFIX = r"(?:第?[零〇一二三四五六七八九十百壹貳參肆伍陸柒捌玖拾\d]+(?:[.．-]\d+)*[章節、.．]?|[（(][一二三四五六七八九十\d]+[）)])"

def preference(text):
    head = re.split(r"[：:\n]",text,1)[0]
    if POLISH.search(text) and not re.search(r"[:：\n]",text) and re.search(r"依|按照|根據|套用|使用|參照|沿用",head):
        return None
    writing_list = "偏好" in head and re.search("撰寫|潤飾|文句|用詞|文風|寫作",text)
    if not ((PREF.search(head) or writing_list) and SAVE.search(head)):
        return None
    if re.search(r"已(?:經)?(?:記住|保存|儲存|記錄)",head) and POLISH.search(text):
        return None
    if NEG.search(head) or re.search(r"是否|有沒有|如何|怎麼|[?？]|查詢|取消|移除|刪除",head):
        raise RuleViolation("沒有變更記憶，請在規則與記憶核對現有偏好。")
    global_scope = bool(re.search(r"全域|跨專題|長期|所有專題|個人",head) or re.search("跨專題|所有專題",text))
    if re.search(r"(只|僅)(?:限|在|用於)?(?:這個|本)專題",text):
        global_scope = False
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    values = [BULLET.sub("",l) for l in lines if BULLET.match(l)]
    if not values:
        pieces = re.split(r"[：:\n]",text,1)
        values = [pieces[1].strip()] if len(pieces)==2 else []
    if not values:
        raise RuleViolation("未找到明確的偏好內容。請在寫作偏好後加冒號或分項列出。")
    return values,global_scope

def section_name(text):
    # Select a target only from request clauses. Constraints describe how to edit.
    actions=r"潤飾|潤稿|修潤|改寫|分析|歸納|學習|修飾|優化"
    protect=r"(?:請|並|但|且|務必|同時|也|須|應|可|要|仍|需|再|以|以及|都){0,4}(?:保留|維持|注意|確保|遵守|不改|不得|避免|不要|不可|不能|勿|別|不增加|不變|不刪|不加入|不新增|不影響|不更動|禁止|尊重|限制條件|要求[：:])"
    clauses=[]
    for c in re.split(r"[，,。！？!?\n；;]",text):
        c=c.strip()
        c=re.sub(r"^(?:請)?(?:根據|按照|依照|參考|依據|套用|依).+?(?="+actions+r")","",c)
        if not re.search(actions,c) and re.match(r"^(?:請)?(?:根據|按照|參考|依據|套用|依照)",c):
            continue
        if re.match(protect,c):
            continue
        c=re.split(r"(?:並|但|且|同時|務必|請|須|應|要|需|也|再|以及|都){1,3}"+protect,c,maxsplit=1)[0]
        if not re.search(actions,c) and re.search(r"不變|不能改|勿改|要保留|保持|不得修改|不要動|原封不動",c):
            continue
        clauses.append(c)
    text="，".join(clauses)
    explicit = re.search(r"(?:第\s*(\d+)\s*(?:節|段)|[「『【]([^」』】\n]{1,32})[」』】](?:章節|一節|段落))",text)
    if explicit:
        return explicit[2] or "第"+explicit[1]+"節"
    names = [k for k in PARTS if k in text and not any(k in n and n in text for n in PARTS if n!=k)]
    if len(names)>1:
        raise RuleViolation("本次辨識到多個章節，請指定要處理的一節，未使用全文代替。")
    if names:
        return names[0]
    if re.search(r"全文|全篇|整份|整篇",text):
        return ""
    if re.search(r"某段|章節|第.{1,6}[章段節]|部分|小節|指定段落|第.{1,3}頁",text):
        raise RuleViolation("請指定章節標題或段號，例如「研究結論」。沒有改用全文。")
    return ""

def source(pid,stage,text,context):
    codes = set(re.findall(r"(?<![a-zA-Z0-9])T\d+(?!\d)",text.upper()))
    versions = set(map(int,re.findall(r"版本\s*[#＃]\s*(\d+)",text)))
    if len(codes)>1 or len(versions)>1:
        raise RuleViolation("請指定單一任務與成果版本。")
    sql = """SELECT DISTINCT v.id,v.deliverable_id,d.owner_member_id,d.name,f.original_name,d.kind
             FROM deliverables d JOIN deliverable_versions v ON v.deliverable_id=d.id
             JOIN stages s ON s.id=d.stage_id JOIN deliverable_tasks dt ON dt.deliverable_id=d.id
             JOIN tasks t ON t.id=dt.task_id LEFT JOIN files f ON f.id=v.file_id
             WHERE d.project_id=? AND s.stage=? AND d.status!='已取消'
             AND t.project_id=d.project_id AND t.stage=s.stage AND t.removed_at IS NULL"""
    args = [pid,stage]
    if codes:
        sql+=" AND upper(t.code)=?"
        args.append(next(iter(codes)))
    if context.get("task_id"):
        sql+=" AND t.id=?"
        args.append(context["task_id"])
    if versions:
        sql+=" AND v.id=?"
        args.append(next(iter(versions)))
    else:
        sql+=" AND v.id=(SELECT max(id) FROM deliverable_versions WHERE deliverable_id=d.id)"
    rows = db.query(sql,args)
    if not versions:
        reports = [r for r in rows if (r["original_name"] or "").lower().endswith(".docx") or r["kind"]=="書面報告"]
        if reports and not re.search("簡報|投影片|PDF",text,re.I):
            rows = reports
    if len(rows)!=1:
        raise RuleViolation("找不到唯一對應的成果。請指定任務代號或成果版本 #編號，未使用課程範本。")
    row=rows[0]
    if re.search("簡報|投影片",text) and row["kind"]!="簡報":
        raise RuleViolation("未確認簡報來源，沒有改用報告。")
    if row["owner_member_id"] is None:
        if re.search(r"我的個人|我的寫作風格|本人文風|我的文風|個人作品|個人寫作風格",text) and not POLISH.search(text):
            raise RuleViolation("此版本是共同成果。請指定自己撰寫的段落或個人作品，不會將共同文風記為個人習慣。")
        label="共同成果"
    else:
        label="成員個別成果（未推定本人作者）"
    return row["id"],label

def validate(pid,vid):
    rows=db.query("""SELECT d.name,d.status,v.sha256,f.original_name FROM deliverable_versions v
        JOIN deliverables d ON d.id=v.deliverable_id LEFT JOIN files f ON f.id=v.file_id
        WHERE v.id=? AND d.project_id=? AND d.status!='已取消'""",(vid,pid))
    if not rows:
        raise RuleViolation("找不到本專題有效成果。")
    row=rows[0]
    if TEMPLATE.search(row["name"]+" "+(row["original_name"] or "")) or db.query(
            "SELECT 1 FROM documents WHERE project_id=? AND sha=? AND doc_type<>'成果文件'",(pid,row["sha256"])):
        raise RuleViolation("此來源為課程文件或疑似範本，不能當作成果或寫作樣本。")

def excerpt(pid,vid,body,part,limit):
    from core import ingest
    validate(pid,vid)
    if part:
        rows=ingest.sections(vid)
        if re.fullmatch(r"第\d+節",part):
            selected=[r["text"] for r in rows if r["seq"]==int(part[1:-1])]
        else:
            lines=body.splitlines()
            def compact(line):
                return re.sub(r"\s+","",line).strip("#：:。")
            heading=re.compile(r"^(?:"+PREFIX+r")?"+re.escape(part)+r"$")
            selected=[]
            for i,line in enumerate(lines):
                if not heading.fullmatch(compact(line)):
                    continue
                block=[]
                for l in lines[i+1:]:
                    k=compact(l)
                    if len(k)<=35 and (re.match("^"+PREFIX+r"[^\d，。]{1,24}$",k) or k in PARTS or k in ("參考文獻","致謝","附錄","建議")):
                        break
                    block.append(l)
                if "".join(block).strip():
                    selected.append("\n".join(block).strip())
            if not selected:
                selected=[r["text"] for r in rows if heading.fullmatch(compact(r["title"]))]
        if len(selected)!=1 or not selected[0].strip():
            raise RuleViolation(f"無法唯一定位「{part}」，請核對章節標題或指定成果段號。未使用全文。")
        body=selected[0]
    # Never include course examples copied into the report as evidence or samples.
    templates=[re.sub(r"\s+","",d["text"] or "") for d in db.query(
        "SELECT filename,doc_type,text FROM documents WHERE project_id=? AND doc_type<>'成果文件'",(pid,))
        if TEMPLATE.search(d["filename"]+d["doc_type"])]
    kept=[]
    for line in body.splitlines():
        key=re.sub(r"\s+","",line)
        if not key or TEMPLATE.search(line) or any(key in t or any(len(x)>=12 and x in t for x in re.split("[。！？]",key)) for t in templates):
            continue
        kept.append(line)
    sample="\n".join(kept).strip()
    if not sample:
        raise RuleViolation("沒有可核對的非範本成果文字，請指定其他章節。")
    if part and len(sample)>limit:
        raise RuleViolation(f"指定章節超過單次 {limit} 字，請指定較短的節或段落。")
    return sample[:limit],len(sample)


def fidelity(edit, sample, body, prefs):
    old=str(edit.get("原文") or "").strip()
    new=str(edit.get("修改後") or "").strip()
    if not old or old not in sample or body.count(old)!=1 or "\n" in old:
        return "原句不在指定範圍內，或無法唯一定位。"
    if not new or old==new or edit.get("方式")!="取代":
        return "僅接受有原句可對照的文字取代。"
    if re.search(r"(?:不要|不用|避免|不使用|禁用|不得|不採用|不應)[^。\n]{0,10}分[號号]",prefs) and re.search("[；;]",new):
        return "修改違反寫作偏好。"
    for pat in (r"[+−-]?\d+(?:[.,]\d+)*[%％]?",r"\b(?:[A-Z]{2,}|[A-Za-z]+[-_0-9][A-Za-z0-9_+-]*)\b" if not re.search("[一-鿿]",old) else r"[A-Za-z][A-Za-z0-9_+-]*",
                r"未能|尚未|無法|不足|不能|不宜|不代表|限制|可能|無顯著|未達|僅|仍需|不|未|法規|合規|遵循|通過|驗證|完成|證實|證明|測試|顯著"):
        if re.findall(pat,old)!=re.findall(pat,new):
            return "數值、術語、限制或成果主張有變化。"
    if re.search(r"[\u4e00-\u9fff]",old):
        if re.sub(r"[\W_]","",old)==re.sub(r"[\W_]","",new) and not re.search("[；;]",old):
            return "只有標點或空格變化，未改善表達。"
        from difflib import SequenceMatcher
        if SequenceMatcher(None,old,new,autojunk=False).ratio()<0.6:
            return "改寫幅度過大，需核對原意。"
    return ""
