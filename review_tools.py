"""成果審核用的一般程式：掃描交件資料夾、切段、程式核驗、把章節對應到任務。這些都不呼叫模型。"""
import hashlib
import threading
import io
import json
import re
from pathlib import Path

import db
from agents.review_agent import QUICK, normalize, quote_score
from file_reader import read_text

SUPPORTED = (".docx", ".pptx", ".pdf", ".ipynb", ".txt", ".md")
WHOLE_REPORT = "整份報告"  # 放在這個子資料夾的檔案，會依章節拆給各任務


# ---------- 交件資料夾 ----------
def safe_name(name):
    return re.sub(r'[\\/:*?"<>|]', "_", name).strip() or "未命名"


def make_folders(root, lines):
    """依負責線建立子資料夾，另外建一個放整份報告的資料夾。回傳建立的資料夾名稱。"""
    root = Path(root)
    made = []
    for name in [safe_name(ln["name"]) for ln in lines] + [WHOLE_REPORT]:
        (root / name).mkdir(parents=True, exist_ok=True)
        made.append(name)
    return made


def scan_folder(pid, stage, root, lines):
    """找出資料夾裡新增或改過的檔案。回傳 [(相對路徑, 負責線或 None, 檔案內容)]，還沒匯入。"""
    root = Path(root)
    if not root.is_dir():
        return []
    known = {(s["source_key"], s["sha"]) for s in db.list_submissions(pid, stage) if s["source"] == "資料夾"}
    by_folder = {safe_name(ln["name"]): ln["name"] for ln in lines}
    found = []
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in SUPPORTED or f.name.startswith(("~$", ".")):
            continue  # 跳過 Word 開啟中的暫存檔與隱藏檔
        rel = f.relative_to(root).as_posix()
        data = f.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        if (rel, sha) in known:
            continue
        top = rel.split("/")[0] if "/" in rel else ""
        line = by_folder.get(top)
        found.append((rel, line, data, sha, top == WHOLE_REPORT))
    # ipynb 先匯入，報告核驗數字時才有 ipynb 的輸出可以比對
    return sorted(found, key=lambda x: not x[0].lower().endswith(".ipynb"))


# ---------- 切段 ----------
CHAPTER = re.compile(r"^(摘要|abstract|參考文獻|references|附錄\s*[A-ZＡ-Ｚ一二三四五]?|"
                     r"[壹貳參叁肆伍陸柒捌玖拾][、.．]|第\s*[一二三四五六七八九十\d]+\s*章)", re.I)


def chunk(filename, data):
    """依檔案類型切成段落。Word 依章節，簡報依頁，PDF 依頁，ipynb 依儲存格。回傳 [{title, text}]。"""
    ext = Path(filename).suffix.lower()
    if ext == ".docx":
        return _chunk_docx(data)
    if ext == ".pptx":
        return _chunk_marked(read_text(filename, data), r"^\[第 (\d+) 頁\]$", "第 {} 頁")
    if ext == ".pdf":
        return _chunk_marked(read_text(filename, data), r"^\[第 (\d+) 頁\]$", "第 {} 頁")
    if ext == ".ipynb":
        return _chunk_ipynb(data)
    return [{"title": filename, "text": read_text(filename, data)}]


def _chunk_docx(data):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    from file_reader import docx_view
    doc = Document(io.BytesIO(docx_view(data)))  # 含追蹤修訂時用全部接受後的內容（插入的文字不會漏掉）
    chunks, cur = [], {"title": "開頭", "text": []}
    for el in doc.element.body.iterchildren():
        tag = el.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(el, doc)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            is_head = CHAPTER.match(text) and (len(text) <= 40 or style.lower().startswith(("heading", "標題")))
            if is_head and (style.lower().startswith(("heading 1", "標題 1")) or not style.lower().startswith(("heading", "標題"))):
                if cur["text"]:
                    chunks.append(cur)
                cur = {"title": text[:40], "text": []}
            cur["text"].append(text)
        elif tag == "tbl":
            t = Table(el, doc)
            for row in t.rows:
                cur["text"].append(" | ".join(dict.fromkeys(c.text.strip().replace("\n", " ") for c in row.cells)))
    if cur["text"]:
        chunks.append(cur)
    return [{"title": c["title"], "text": "\n".join(c["text"])} for c in chunks]


def _chunk_marked(text, pattern, title_fmt):
    chunks, cur = [], None
    for line in text.splitlines():
        m = re.match(pattern, line.strip())
        if m:
            if cur:
                chunks.append(cur)
            cur = {"title": title_fmt.format(m.group(1)), "text": []}
        elif cur is not None:
            cur["text"].append(line)
    if cur:
        chunks.append(cur)
    return [{"title": c["title"], "text": "\n".join(c["text"])} for c in chunks]


def _chunk_ipynb(data):
    nb = json.loads(data.decode("utf-8", errors="replace"))
    out = []
    for i, cell in enumerate(nb.get("cells", []), 1):
        src = "".join(cell.get("source", []))
        texts = []
        for o in cell.get("outputs", []) or []:
            if o.get("output_type") == "error":
                texts.append(f"[錯誤] {o.get('ename', '')}: {o.get('evalue', '')}")
            elif "text" in o:
                texts.append("".join(o["text"])[:2000])
            elif "data" in o and "text/plain" in o["data"]:
                texts.append("".join(o["data"]["text/plain"])[:2000])
        body = src + ("\n[輸出]\n" + "\n".join(texts) if texts else "")
        out.append({"title": f"儲存格 {i}（{'程式' if cell.get('cell_type') == 'code' else '說明'}）", "text": body,
                    "exec": cell.get("execution_count"), "kind": cell.get("cell_type")})
    return out


# ---------- 程式核驗 ----------
NUM = re.compile(r"(?<![\d.])(\d+\.\d+|\d+(?:\.\d+)?\s*%)")


def _num_forms(token):
    """把 87.3% 與 0.873 視為同一個數字，回傳可能的寫法。"""
    t = token.replace(" ", "")
    forms = {t.rstrip("%")}
    try:
        v = float(t.rstrip("%"))
        if t.endswith("%"):
            forms |= {f"{v / 100:.4f}".rstrip("0").rstrip("."), f"{v / 100:.3f}".rstrip("0").rstrip(".")}
        elif v < 1:
            forms |= {f"{v * 100:.2f}".rstrip("0").rstrip("."), f"{v * 100:.1f}".rstrip("0").rstrip(".")}
    except ValueError:
        pass
    return forms


def notebook_numbers(pid, stage):
    """專題中所有 ipynb 輸出裡的數字，報告的數字拿來跟這裡比對。"""
    pool = set()
    for s in db.list_submissions(pid, stage):
        if s["filename"].lower().endswith(".ipynb"):
            for c in json.loads(s["chunks"] or "[]"):
                out = c["text"].split("[輸出]", 1)[-1] if "[輸出]" in c["text"] else ""
                for tok in re.findall(r"\d+\.\d+", out):
                    pool.add(tok)
                    # 輸出常有很多位小數，報告通常只寫到 2 到 4 位
                    for k in (1, 2, 3, 4):
                        try:
                            pool.add(f"{round(float(tok), k):.{k}f}")
                        except ValueError:
                            pass
    return pool


CITE = re.compile(r"([A-Z][A-Za-z\-']+)(?:\s+et\s+al\.)?(?:\s+(?:&|and)\s+[A-Z][A-Za-z\-']+)?,?\s*\(?((?:19|20)\d{2})[a-z]?\)?")


RESULT_CHAPTER = re.compile(r"摘要|abstract|方法|實驗|結果|分析|討論|結論", re.I)
NOT_RESULT_BEFORE = re.compile(r"(例[：:]\s*[^\n|]*|[A-Za-z]\s?v?|BY\s|版本\s?)$")
NOT_RESULT_AFTER = re.compile(r"\s?(公分|cm|pt|倍|頁|字|行|版)")


def verify(pid, stage, filename, chunks):
    """程式核驗，不用模型。回傳 [{level: ok/warn/info, item, detail}]。"""
    results = []
    ext = Path(filename).suffix.lower()
    if ext == ".ipynb":
        code = [c for c in chunks if c.get("kind") == "code"]
        errors = [c["title"] for c in code if "[錯誤]" in c["text"]]
        results.append({"level": "warn" if errors else "ok", "item": "程式執行錯誤",
                        "detail": ("有錯誤輸出：" + "、".join(errors)) if errors else f"{len(code)} 個程式儲存格都沒有錯誤輸出"})
        counts = [c["exec"] for c in code if c.get("exec")]
        not_run = [c["title"] for c in code if not c.get("exec") and c["text"].strip()]
        ordered = counts == sorted(counts) and len(counts) == len(set(counts))
        results.append({"level": "ok" if ordered and not not_run else "warn", "item": "執行順序",
                        "detail": "由上而下依序執行" if ordered and not not_run else
                        ("執行順序有跳動，可能不是從頭重新執行。" if not ordered else "") +
                        (f"有 {len(not_run)} 個程式儲存格沒有執行過。" if not_run else "")})
        return results

    body = "\n".join(c["text"] for c in chunks if not re.match(r"^(參考文獻|references)", c["title"], re.I))
    # 1. 報告中的數字是否出現在組員 ipynb 的輸出裡
    pool = notebook_numbers(pid, stage)
    if pool:
        missing = []
        # 只比對會寫到自己實驗數字的章節。文獻探討的數字來自別人的論文，本來就不會在 ipynb 裡
        for c in chunks:
            if not RESULT_CHAPTER.search(c["title"]):
                continue
            for m in NUM.finditer(c["text"]):
                tok = m.group(0)
                before, after = c["text"][max(0, m.start() - 12): m.start()], c["text"][m.end(): m.end() + 4]
                if NOT_RESULT_BEFORE.search(before) or NOT_RESULT_AFTER.match(after):
                    continue  # 版本號、版面設定、範例數字，不是實驗結果
                if not (_num_forms(tok) & pool) and len(missing) < 15:
                    missing.append(f"{tok.strip()}（{c['title']}）")
        results.append({"level": "warn" if missing else "ok", "item": "數字與 ipynb 輸出一致",
                        "detail": ("以下數字在組員交的 ipynb 輸出中找不到，請確認來源：" + "、".join(missing)) if missing
                        else "摘要、方法、結果、結論章節中的小數與百分比都能在 ipynb 輸出中找到"})
    else:
        results.append({"level": "info", "item": "數字與 ipynb 輸出一致", "detail": "專題中還沒有 ipynb，無法比對數字"})
    # 2. 內文引用與參考文獻是否對應
    ref = "\n".join(c["text"] for c in chunks if re.match(r"^(參考文獻|references)", c["title"], re.I))
    if ref:
        cited = {(a, y) for a, y in CITE.findall(body)}
        missing = sorted(f"{a}（{y}）" for a, y in cited if not (a in ref and y in ref))
        results.append({"level": "warn" if missing else "ok", "item": "內文引用都列在參考文獻",
                        "detail": ("內文有引用、但參考文獻找不到：" + "、".join(missing[:15])) if missing
                        else f"內文引用的 {len(cited)} 筆都在參考文獻中"})
        entries = [ln for ln in ref.splitlines() if re.search(r"(19|20)\d{2}", ln) and len(ln) > 20]
        unused = [e[:30] for e in entries if (m := re.match(r"\s*([A-Z][A-Za-z\-']+)", e)) and m.group(1) not in body]
        results.append({"level": "warn" if unused else "ok", "item": "參考文獻都有在內文引用",
                        "detail": ("參考文獻有列、但內文沒有引用：" + "、".join(unused[:10])) if unused
                        else f"參考文獻 {len(entries)} 筆都有在內文出現"})
    return results


# ---------- 對應任務 ----------
NUMERALS = {"壹": 1, "貳": 2, "參": 3, "叁": 3, "肆": 4, "伍": 5, "陸": 6, "柒": 7, "捌": 8,
            "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8}


def chapters_in(text):
    """找出一段文字提到的章節編號，例如「第參章與第肆章」得到 {3, 4}，「第伍章撰寫」得到 {5}。"""
    out = set()
    for m in re.finditer(r"第\s*([壹貳參叁肆伍陸柒捌一二三四五六七八\d])\s*章|(?<![一-鿿])([壹貳參叁肆伍陸柒捌])(?:[、.．]|章)", text or ""):
        tok = m.group(1) or m.group(2)
        out.add(int(tok) if tok.isdigit() else NUMERALS[tok])
    for key in ("摘要", "附錄", "參考文獻"):
        if key in (text or ""):
            out.add(key)
    return out


def chunk_chapter(title):
    if re.match(r"^(摘要|abstract)", title, re.I):
        return "摘要"
    if re.match(r"^(參考文獻|references)", title, re.I):
        return "參考文獻"
    if title.startswith("附錄"):
        return "附錄"
    m = re.match(r"^\s*(?:第\s*)?([壹貳參叁肆伍陸柒捌一二三四五六七八\d])", title)
    if m:
        tok = m.group(1)
        return int(tok) if tok.isdigit() else NUMERALS.get(tok)
    return None


def map_report(chunks, tasks):
    """整份報告：依章節把段落分給提到該章節的任務。回傳 ({任務編號: [段落索引]}, [沒對到的段落標題])。"""
    writing = [t for t in tasks if t["task_type"] in ("文件撰寫", "文獻整理", "其他")]
    text = {t["code"]: f"{t['name']} {t['description'] or ''} {t['deliverable'] or ''}" for t in writing}
    want = {code: chapters_in(x) for code, x in text.items()}
    mapping, unmatched = {}, []
    for i, c in enumerate(chunks):
        ch = chunk_chapter(c["title"])
        # 任務寫了章節編號就用編號對，沒有寫就看章名的關鍵詞，例如「壹、緒論」對到「撰寫文獻與緒論」
        words = [w for w in re.split(r"[與和及、\s]+", re.sub(r"^\s*(第\s*\S\s*章|[壹貳參叁肆伍陸柒捌一二三四五六七八\d][、.．])", "", c["title"])) if len(w) >= 2]
        hit = [code for code, chs in want.items()
               if (ch is not None and ch in chs) or (ch is not None and any(w in text[code] for w in words))]
        for code in hit:
            mapping.setdefault(code, []).append(i)
        if not hit and c["title"] != "開頭":
            unmatched.append(c["title"])
    return mapping, unmatched


def guess_tasks(filename, line, tasks):
    """一般交件：依檔案類型猜這份成果屬於負責線的哪個任務。組長可以再改。"""
    ext = Path(filename).suffix.lower()
    mine = [t for t in tasks if t["line"] == line]
    if ext == ".ipynb":
        want = ("數據分析", "模型訓練", "系統開發")
    elif ext == ".pptx":
        want = ("簡報製作",)
    else:
        want = ("文件撰寫", "文獻整理", "其他")
    hit = [t["code"] for t in mine if t["task_type"] in want]
    return hit or [t["code"] for t in mine]


def reverify_reports(pid, stage):
    """有新的 ipynb 進來時，已經匯入的報告重新比對數字（只是程式核驗，不會呼叫模型）。"""
    for s in db.list_submissions(pid, stage):
        if not s["filename"].lower().endswith(".ipynb"):
            new = verify(pid, stage, s["filename"], json.loads(s["chunks"] or "[]"))
            db.update_submission(s["id"], verify=json.dumps(new, ensure_ascii=False))


INGEST_LOCK = threading.Lock()  # 頁面同時重跑兩次時，同一個檔案只匯入一次


def ingest(pid, stage, filename, data, line, source, source_key="", sha="", author="", whole=False, quick=False):
    """匯入一份成果：讀文字、切段、程式核驗、對應任務。回傳新成果的編號。
    quick：這個階段沒有分工，整份成果直接對照目標（快速審核）。"""
    with INGEST_LOCK:
        sha = sha or hashlib.sha256(data).hexdigest()
        for s in db.list_submissions(pid, stage):
            if source_key and s["source_key"] == source_key and s["sha"] == sha:
                return s["id"]  # 已經匯入過同一個版本
        return _ingest(pid, stage, filename, data, line, source, source_key, sha, author, whole, quick)


def _ingest(pid, stage, filename, data, line, source, source_key, sha, author, whole, quick=False):
    tasks = db.list_tasks(pid, stage)
    try:
        text = read_text(filename, data)
        chunks = chunk(filename, data)
    except Exception as e:  # 期中承諾：檔案無法讀取時立即通知組長（D2）
        from core import ingest
        ingest.notify_unreadable(pid, Path(filename).name, f"legacy:{sha or hashlib.sha256(data).hexdigest()}",
                                 f"{type(e).__name__}"[:100])
        raise
    mapping = {}
    if quick:
        codes, whole = [QUICK], True
    elif whole:
        mapping, _ = map_report(chunks, tasks)
        codes = list(mapping)
    else:
        codes = guess_tasks(filename, line, tasks)
    same = [s for s in db.list_submissions(pid, stage) if source_key and s["source_key"] == source_key]
    folder = db.DATA_DIR / "projects" / str(pid) / stage / "成果"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{len(db.list_submissions(pid, stage)) + 1}_{safe_name(Path(filename).name)}"
    path.write_bytes(data)
    if not author and line:
        owners = {t["assignee"] for t in tasks if t["line"] == line and t["assignee"]}
        author = "、".join(sorted(owners))
    sid = db.add_submission(
        project_id=pid, stage=stage, line=line or ("" if not whole else WHOLE_REPORT), task_codes=db.SEP.join(codes),
        filename=Path(filename).name, path=db.store_path(path), source=source, source_key=source_key,
        sha=sha or hashlib.sha256(data).hexdigest(), version_no=len(same) + 1, author=author, text=text,
        chunks=json.dumps(chunks, ensure_ascii=False), mapping=json.dumps(mapping),
        status="待審核" if codes else "待指定任務")
    # 核驗放在寫入之後，ipynb 的數字才會被算進比對用的數字池
    db.update_submission(sid, verify=json.dumps(verify(pid, stage, filename, chunks), ensure_ascii=False))
    if filename.lower().endswith(".ipynb"):
        reverify_reports(pid, stage)
    db.log(pid, "系統", "匯入組員成果", basis=source + (f"：{source_key}" if source_key else ""),
           result=f"{Path(filename).name}（第 {len(same) + 1} 版，對應 {db.SEP.join(codes) or '未對應'}）", stage=stage)
    return sid
