"""把上傳的檔案轉成文字，交給 Agent 閱讀。支援 Word、簡報、PDF、ipynb 與純文字。"""
import io
import re
import json
from pathlib import Path


def read_text(filename, data: bytes, view="accepted"):
    """view 只影響含追蹤修訂的 Word 檔：accepted（全部接受後，預設，審核、核驗、比較都用這個）、original（原稿）。
    都是在記憶體裡的副本處理，不修改原檔。"""
    ext = Path(filename).suffix.lower()
    if ext == ".docx":
        return _docx(docx_view(data, view))
    if ext == ".pptx":
        return _pptx(data)
    if ext == ".pdf":
        return _pdf(data)
    if ext == ".ipynb":
        return _ipynb(data)
    if ext in (".txt", ".md", ".csv"):
        return data.decode("utf-8", errors="replace")
    raise ValueError(f"目前不支援 {ext} 檔案，請轉成 docx、pptx、pdf、ipynb 或 txt。")


def docx_view(data, view="accepted"):
    """含追蹤修訂時，回傳指定讀法的副本（python-docx 直接讀會漏掉 w:ins 裡的插入文字）。沒有修訂時原樣回傳。"""
    if view not in ("accepted", "original"):
        raise ValueError("view 只能是 accepted 或 original")
    from core import word_revise
    if not word_revise.has_revisions(data):
        return data
    return word_revise.accept_all(data) if view == "accepted" else word_revise.reject_all(data)


def _docx(data):
    from docx import Document

    doc = Document(io.BytesIO(data))
    lines = [p.text for p in doc.paragraphs if p.text.strip()]
    for t_i, table in enumerate(doc.tables, 1):
        lines.append(f"[表格 {t_i}]")
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _pptx(data):
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    lines = []
    for i, slide in enumerate(prs.slides, 1):
        lines.append(f"[第 {i} 頁]")
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                lines.append(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    lines.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(lines)


def _pdf(data):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages, 1):
        pages.append(f"[第 {i} 頁]\n{page.extract_text() or ''}")
    return "\n".join(pages)


def _ipynb(data):
    """只取出文字與程式碼，圖片不放進來，避免浪費 token。"""
    nb = json.loads(data.decode("utf-8"))
    lines = []
    for i, cell in enumerate(nb.get("cells", []), 1):
        src = "".join(cell.get("source", []))
        lines.append(f"[第 {i} 格，{cell.get('cell_type')}]\n{src}")
        for out in cell.get("outputs", []):
            if out.get("output_type") == "error":
                lines.append(f"（錯誤）{out.get('ename')}: {out.get('evalue')}")
            text = out.get("text") or out.get("data", {}).get("text/plain")
            if text:
                lines.append("（輸出）" + "".join(text)[:2000])
    return "\n".join(lines)


def parse_pages(spec):
    """「22-36」「22-36, 40」轉成頁碼集合。格式不對回傳空集合。"""
    pages = set()
    for part in re.split(r"[,，、\s]+", (spec or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[-~－到至]\s*(\d+)", part)
        if m:
            a, b = sorted((int(m.group(1)), int(m.group(2))))
            pages |= set(range(a, b + 1))
        elif part.isdigit():
            pages.add(int(part))
        else:
            return set()
    return pages


def select_pages(text, spec):
    """只留下指定頁數的內容（PDF 與簡報讀出來的文字有「[第 N 頁]」標記）。"""
    want = parse_pages(spec)
    if not want:
        return text
    out, keep = [], False
    for line in (text or "").splitlines():
        m = re.match(r"^\[第 (\d+) 頁\]$", line.strip())
        if m:
            keep = int(m.group(1)) in want
        if keep:
            out.append(line)
    return "\n".join(out)


PAGE_HINT = re.compile(r"(期末|期中|final|midterm)", re.I)
PAGE_WORK = re.compile(r"(報告|簡報|專題|評分|繳交|上台|presentation|report)", re.I)


def suggest_pages(text, min_pages=15):
    """長的 PDF 或簡報，找出寫到「期中／期末」加上報告、評分等字的頁面，建議只用那一段。
    回傳 {"期末": "22-36", ...}，頁數不多或找不到時回傳空字典。"""
    pages, cur = {}, None
    for line in (text or "").splitlines():
        m = re.match(r"^\[第 (\d+) 頁\]$", line.strip())
        if m:
            cur = int(m.group(1))
            pages[cur] = ""
        elif cur is not None:
            pages[cur] += line + "\n"
    if len(pages) < min_pages:
        return {}
    out = {}
    for stage, pat in (("期中", r"期中|midterm"), ("期末", r"期末|final")):
        hit = [n for n, t in pages.items() if re.search(pat, t, re.I) and PAGE_WORK.search(t)]
        if hit and len(hit) < len(pages) * 0.8:
            out[stage] = f"{min(hit)}-{max(hit)}" if max(hit) > min(hit) else str(hit[0])
    return out


ORAL_PAGES = re.compile(r"第?\s*(\d{1,3})\s*(?:頁)?\s*[-~－到至]\s*(?:第\s*)?(\d{1,3})\s*頁")


def page_count(text):
    return len(re.findall(r"^\[第 \d+ 頁\]$", text or "", re.M))


def pages_from_notes(doc, notes):
    """老師口頭說「期末看課程介紹的第 22 到 36 頁」時，從課堂筆記找出頁數，回傳 (頁數, 依據) 或 (None, "")。
    筆記要提到這份檔案的名稱（例如「課程介紹」），或這個階段只有這一份長檔案。"""
    stem = Path(doc["filename"]).stem
    words = [w for w in re.split(r"[\s_\-（）()]+", stem) if len(w) >= 2 and not w.isdigit()]
    for n in notes:
        for m in ORAL_PAGES.finditer(n["text"] or ""):
            near = (n["text"] or "")[max(0, m.start() - 40): m.end() + 10]
            named = any(w in near for w in words) or any(w[:2] in near for w in words if len(w) >= 4)
            if named or n.get("only_long"):
                a, b = sorted((int(m.group(1)), int(m.group(2))))
                return f"{a}-{b}", f"你記下的老師口頭說明「{near.strip()}」"
    return None, ""
