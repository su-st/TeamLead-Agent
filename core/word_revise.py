"""真正的 Word 追蹤修訂（期中承諾 F6）：產生的修改副本用 Word 的「追蹤修訂」呈現，組員可以在 Word 裡逐項接受或拒絕。

- 取代：原文用 <w:del> 標成刪除，新文字用 <w:ins> 標成插入，緊接在原位置
- 只拆開被修改到的那幾個文字片段（run），同一段落其他文字的粗體、斜體、字型都不變
- 新文字沿用被取代文字的格式。補充的段落沿用內文段落格式，段落記號也標成插入
- 原件不修改，產生新的檔案。每一項修改都有結果（已套用或沒有套用與原因），作為修訂明細
- 找不到原文、原文跨段落、落在欄位或超連結裡等無法安全修改的情況，標為沒有套用並說明原因，不猜位置
"""
import copy
import io
import re
from datetime import datetime, timezone

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
AUTHOR = "組長小助理（製作 Agent）"


def _q(tag):
    return f"{{{W}}}{tag}"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Ids:
    def __init__(self, doc):
        used = [int(x) for x in re.findall(r'w:id="(\d+)"', doc.element.xml)]
        self.n = max(used, default=0) + 1

    def next(self):
        self.n += 1
        return str(self.n)


TRANSPARENT = ("proofErr", "bookmarkStart", "bookmarkEnd", "rPr", "pPr")


def _groups(p):
    """段落裡連續的一般文字片段（run）。追蹤修訂、超連結、欄位等其他元素會把段落切開，
    修改不能跨過它們（否則會把文字搬到錯的位置）。回傳 [[(run, 文字或 None)]]，None 代表欄位 run。"""
    groups, cur = [], []
    for el in p._p.iterchildren():
        tag = el.tag.split("}")[-1]
        if tag == "r":
            if el.find(_q("fldChar")) is not None or el.find(_q("instrText")) is not None:
                cur.append((el, None))
            else:
                cur.append((el, "".join(t.text or "" for t in el.iter(_q("t")))))
        elif tag in TRANSPARENT:
            continue
        else:
            if cur:
                groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def _plain_runs(r):
    """只有文字的 run 才能安全拆開（沒有圖片、分頁、tab 等其他元素）。"""
    return all(c.tag in (_q("rPr"), _q("t")) for c in r)


def _split(r, cut):
    """把一個 run 在第 cut 個字切成兩個，格式相同。回傳 (前, 後)。"""
    text = "".join(t.text or "" for t in r.iter(_q("t")))
    left = copy.deepcopy(r)
    right = copy.deepcopy(r)
    for node, part in ((left, text[:cut]), (right, text[cut:])):
        ts = list(node.iter(_q("t")))
        for t in ts[1:]:
            t.getparent().remove(t)
        ts[0].text = part
        ts[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    r.addprevious(left)
    r.addprevious(right)
    r.getparent().remove(r)
    return left, right


def _find(raw, original):
    """在段落文字裡找原文。先找完全相同，再忽略空白差異。回傳 (start, end) 或 None。"""
    i = raw.find(original)
    if i >= 0:
        return i, i + len(original)
    want = re.sub(r"\s+", "", original)
    if not want:
        return None
    idx = [k for k, ch in enumerate(raw) if not ch.isspace()]
    flat = "".join(raw[k] for k in idx)
    j = flat.find(want)
    if j < 0:
        return None
    return idx[j], idx[j + len(want) - 1] + 1


def track_replace(p, original, new, ids, author=AUTHOR, date=None):
    """在段落 p 裡把 original 用追蹤修訂換成 new。成功回傳 None，失敗回傳原因。"""
    runs, hit = None, None
    for g in _groups(p):
        h = _find("".join(t or "" for _, t in g), original)
        if h:
            runs, hit = g, h
            break
    if not hit:
        return "原文不在這個段落的一般文字裡（可能在超連結、欄位、前一項修改的範圍或跨段落）"
    s, e = hit
    pos, involved = 0, []
    for r, t in runs:
        n = len(t or "")
        if t is not None and pos < e and pos + n > s:
            involved.append((r, pos, n))
        elif t is None and s <= pos < e:
            return "原文包含欄位（例如頁碼、目錄），不能安全修改"
        pos += n
    if not all(_plain_runs(r) for r, _, _ in involved):
        return "原文所在的文字片段含有圖片、分頁或其他物件，為了不破壞格式沒有修改"
    middle = []
    for r, start, n in involved:
        a, b = max(s - start, 0), min(e - start, n)
        cur = r
        if b < n:
            cur, _ = _split(cur, b)
        if a > 0:
            _, cur = _split(cur, a)
        middle.append(cur)
    date = date or _now()
    dele = p._p.makeelement(_q("del"), {_q("id"): ids.next(), _q("author"): author, _q("date"): date})
    middle[0].addprevious(dele)
    for r in middle:
        for t in list(r.iter(_q("t"))):
            t.tag = _q("delText")
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        dele.append(r)
    if new:
        ins = p._p.makeelement(_q("ins"), {_q("id"): ids.next(), _q("author"): author, _q("date"): date})
        run = copy.deepcopy(middle[0])
        for c in list(run):
            if c.tag != _q("rPr"):
                run.remove(c)
        t = run.makeelement(_q("t"), {})
        t.text = new
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        run.append(t)
        ins.append(run)
        dele.addnext(ins)
    return None


def track_insert_after(p, text, ids, src=None, author=AUTHOR, date=None):
    """在段落 p 後面插入一個新段落（追蹤修訂的插入），格式沿用 src 段落（預設 p）。"""
    date = date or _now()
    src = src if src is not None else p
    new_p = copy.deepcopy(src._p)
    for c in list(new_p):
        if c.tag != _q("pPr"):
            new_p.remove(c)
    ppr = new_p.find(_q("pPr"))
    if ppr is None:
        ppr = new_p.makeelement(_q("pPr"), {})
        new_p.insert(0, ppr)
    rpr = ppr.find(_q("rPr"))
    if rpr is None:
        rpr = ppr.makeelement(_q("rPr"), {})
        ppr.append(rpr)
    rpr.append(rpr.makeelement(_q("ins"), {_q("id"): ids.next(), _q("author"): author, _q("date"): date}))  # 段落記號也是插入的
    ins = new_p.makeelement(_q("ins"), {_q("id"): ids.next(), _q("author"): author, _q("date"): date})
    first = next(src._p.iterchildren(_q("r")), None)
    run = new_p.makeelement(_q("r"), {})
    if first is not None and first.find(_q("rPr")) is not None:
        run.append(copy.deepcopy(first.find(_q("rPr"))))
    t = run.makeelement(_q("t"), {})
    t.text = text
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    run.append(t)
    ins.append(run)
    new_p.append(ins)
    p._p.addnext(new_p)


def _paragraphs(doc):
    for p in doc.paragraphs:
        yield p
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                yield from cell.paragraphs


def _is_heading(p):
    name = ((p.style.name if p.style is not None else "") or "").lower()
    return name.startswith(("heading", "標題", "title"))


def revise(data, edits, author=AUTHOR):
    """套用修改。edits：[{方式: 取代/新增, 原文, 修改後, ...}]，每一項會寫回 狀態 與 原因。回傳新的 docx 位元組。"""
    from docx import Document
    from docx.text.paragraph import Paragraph
    doc = Document(io.BytesIO(data))
    before = [re.sub(r"\s+", "", p.text) for p in _paragraphs(Document(io.BytesIO(data)))]  # 修改前的文字，用來說明沒有套用的原因
    ids = _Ids(doc)
    date = _now()
    for e in edits:
        orig = (e.get("原文") or "").strip()
        flat = re.sub(r"\s+", "", orig)
        target = next((p for p in _paragraphs(doc) if flat and flat in re.sub(r"\s+", "", p.text)), None)
        if target is None:
            overlap = flat and any(flat in b for b in before)
            e["狀態"], e["原因"] = "沒有套用", ("原文和前一項修改的範圍重疊，為了不改錯位置沒有套用" if overlap else "找不到原文所在的段落")
            continue
        if e.get("方式") == "取代":
            why = track_replace(target, orig, e.get("修改後") or "", ids, author, date)
            if why:
                e["狀態"], e["原因"] = "沒有套用", why
                continue
        else:
            src = target
            if _is_heading(target):  # 原文是標題：新段落改用標題下面第一段內文的格式，才不會變成標題
                for el in target._p.itersiblings():
                    if el.tag == _q("p") and not _is_heading(Paragraph(el, target._parent)):
                        src = Paragraph(el, target._parent)
                        break
            track_insert_after(target, e.get("修改後") or "", ids, src=src, author=author, date=date)
        e["狀態"] = "已套用"
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def changes(data):
    """讀出 docx 裡的追蹤修訂（給修訂明細與測試）。回傳 [{type: 插入/刪除, text, author, date}]。"""
    from docx import Document
    doc = Document(io.BytesIO(data))
    out = []
    for el in doc.element.body.iter(_q("ins"), _q("del")):
        if el.getparent().tag == _q("rPr"):
            continue  # 段落記號
        kind = "插入" if el.tag == _q("ins") else "刪除"
        text = "".join(x.text or "" for x in el.iter(_q("t"), _q("delText")))
        out.append({"type": kind, "text": text, "author": el.get(_q("author")), "date": el.get(_q("date"))})
    return out


def has_revisions(data):
    """Word 檔裡有沒有還沒定案（沒有被接受或拒絕）的追蹤修訂。"""
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
    except (KeyError, zipfile.BadZipFile):
        return False
    return bool(re.search(r"<w:(ins|del|moveFrom|moveTo)\b", xml))


def _merge_deleted_marks(body):
    """段落記號被刪除（w:pPr/w:rPr/w:del）：接受時和下一段合併，和 Word 的行為相同。"""
    for p in list(body.iter(_q("p"))):
        ppr = p.find(_q("pPr"))
        rpr = ppr.find(_q("rPr")) if ppr is not None else None
        mark = rpr.find(_q("del")) if rpr is not None else None
        if mark is None:
            continue
        rpr.remove(mark)
        nxt = p.getnext()
        if nxt is not None and nxt.tag == _q("p"):
            for c in list(nxt):
                if c.tag != _q("pPr"):
                    p.append(c)
            nxt.getparent().remove(nxt)


def accept_all(data):
    """在記憶體裡模擬 Word 的「全部接受」：刪除的拿掉、插入的保留、搬移以新位置為準。不修改原檔。"""
    from docx import Document
    doc = Document(io.BytesIO(data))
    body = doc.element.body
    for d in list(body.iter(_q("del"), _q("moveFrom"))):
        if d.getparent() is not None and d.getparent().tag != _q("rPr"):
            d.getparent().remove(d)
    for i in list(body.iter(_q("ins"), _q("moveTo"))):
        parent = i.getparent()
        if parent is None:
            continue
        if parent.tag == _q("rPr"):
            parent.remove(i)
            continue
        for c in list(i):
            i.addprevious(c)
        parent.remove(i)
    _merge_deleted_marks(body)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def reject_all(data):
    """在記憶體裡模擬「全部拒絕」：插入的拿掉、刪除的還原（原稿）。不修改原檔。"""
    from docx import Document
    doc = Document(io.BytesIO(data))
    body = doc.element.body
    for i in list(body.iter(_q("ins"), _q("moveTo"))):
        parent = i.getparent()
        if parent is None:
            continue
        if parent.tag == _q("rPr"):  # 插入的段落：整段拿掉（段落裡如果還有原本的文字，先併到前一段）
            p = parent.getparent().getparent()
            keep = [c for c in p if c.tag not in (_q("pPr"), _q("ins"))]
            prev = p.getprevious()
            if keep and prev is not None and prev.tag == _q("p"):
                for c in keep:
                    prev.append(c)
            if p.getparent() is not None:
                p.getparent().remove(p)
            continue
        parent.remove(i)
    for d in list(body.iter(_q("del"), _q("moveFrom"))):
        parent = d.getparent()
        if parent is None:
            continue
        if parent.tag == _q("rPr"):
            parent.remove(d)
            continue
        for r in list(d):
            for t in r.iter(_q("delText")):
                t.tag = _q("t")
            d.addprevious(r)
        parent.remove(d)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def views(data):
    """同一份 Word 檔的三種讀法：原稿（全部拒絕）、全部接受後、以及還沒定案的修訂清單。"""
    return {"has_revisions": has_revisions(data), "accepted": accept_all(data), "original": reject_all(data),
            "pending": changes(data)}
