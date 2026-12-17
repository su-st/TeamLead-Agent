"""程式核驗（D4）：跨文件一致性、報告數字與 ipynb 輸出比對、文獻查證。全部用程式規則，不呼叫模型，不連網。

結果記在 verifications（通過、不通過、無法核驗），依據寫在 evidence。這些是提醒組長注意的核驗紀錄，
不是驗收結果，也不會自動改任務狀態。

- 跨文件一致性：簡報與報告（或任兩個成果版本）裡「同一個名稱的數字」不同就列出來。簡報有、報告完全沒有的數字另外列出。
  抓不到可以比的數字時是「無法核驗」，不當成一致
- 數字與 ipynb 輸出：報告的摘要、方法、結果、結論章節中的小數與百分比，要能在同一個專題階段的 ipynb 輸出裡找到
  （87.3% 與 0.873 視為同一個）。專題沒有 ipynb 時是「無法核驗」
- 文獻查證：內文引用與參考文獻清單互相對照（引用了但清單沒有、清單有但沒有引用、年份不一致）。
  文獻是否真實存在、內容是否支持論點需要查詢外部資料庫，目前沒有連網也沒有授權的查詢服務，一律標「無法判定」並說明，
  不用模型的記憶判斷文獻存不存在
"""
import json
import re

import db
from core import deliverables
from core.tx import RuleViolation

NUM = r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(%|％|個|人|筆|份|次|元|萬|億|名|項|天|小時|分鐘|秒|倍)?"
LABELED = re.compile(r"([一-鿿A-Za-z][一-鿿A-Za-z0-9 \-_]{1,15}?)\s*(?:為|是|達|約|共|：|:|＝|=|有)\s*" + NUM)
BARE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?\s*[%％]|\d+\.\d+)")  # 百分比放前面，87.3% 才會整個抓到
STOP_LABELS = {"第", "圖", "表", "頁", "版本", "章", "節", "年", "月", "日"}


def _text(version_id):
    from core import review_flow
    return review_flow._content(version_id) or ""


def _value(num, unit):
    try:
        v = float(num.replace(",", ""))
    except ValueError:
        return None
    return v / 100 if unit in ("%", "％") else v


def labeled_numbers(text):
    """回傳 {名稱: [(數值, 原文片段)]}。名稱取數字前面最近的一段詞，去掉空白。"""
    out = {}
    for m in LABELED.finditer(text or ""):
        label = re.sub(r"\s+", "", m.group(1))
        label = re.split(r"[，。、；,.;（）()「」]", label)[-1]
        if len(label) < 2 or label in STOP_LABELS or label.isdigit():
            continue
        v = _value(m.group(2), m.group(3))
        if v is None:
            continue
        out.setdefault(label, []).append((v, m.group(0).strip()[:40]))
    return out


def _num_forms(token):
    from review_tools import _num_forms as f
    return f(token.replace("％", "%"))


def consistency(version_a, version_b, by="核驗Agent", record=True):
    """比對兩個成果版本（例如簡報與報告）的數字。回傳 {result, conflicts, only_in_b, compared}。"""
    if version_a == version_b:
        raise RuleViolation("要比較兩個不同的版本。")
    pa = db.query("SELECT d.project_id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id WHERE v.id=?", (version_a,))
    pb = db.query("SELECT d.project_id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id WHERE v.id=?", (version_b,))
    if not pa or not pb:
        raise RuleViolation("找不到成果版本。")
    if pa[0]["project_id"] != pb[0]["project_id"]:
        raise RuleViolation("只能比較同一個專題的成果。")
    ta, tb = _text(version_a), _text(version_b)
    out = compare_text(ta, tb, version_a, version_b)
    result,summary,conflicts,only_b = (out[k] for k in ("result","summary","conflicts","only_in_b"))
    if record:
        ev = json.dumps({"summary": summary, "conflicts": conflicts[:10], "only_in_b": only_b[:10], "other_version": None},
                        ensure_ascii=False)
        for vid, other in ((version_a, version_b), (version_b, version_a)):
            deliverables.add_verification(vid, "跨文件一致性", result, ev.replace('"other_version": null', f'"other_version": {other}'))
    return out


def compare_text(ta,tb,version_a=None,version_b=None):
    na, nb = labeled_numbers(ta), labeled_numbers(tb)
    conflicts, compared = [], 0
    for label in sorted(set(na) & set(nb)):
        va = {round(v, 6) for v, _ in na[label]}
        vb = {round(v, 6) for v, _ in nb[label]}
        compared += 1
        if not (va & vb):
            conflicts.append({"label": label, "a": [s for _, s in na[label]][:3], "b": [s for _, s in nb[label]][:3]})
    pool_a = set()
    for tok in BARE.findall(ta):
        pool_a |= _num_forms(tok)
    only_b = []
    for tok in dict.fromkeys(BARE.findall(tb)):
        if not (_num_forms(tok) & pool_a):
            only_b.append(tok.strip())
    if not ta.strip() or not tb.strip():
        result, summary = "無法核驗", "其中一個版本讀不到文字"
    elif conflicts:
        result, summary = "不通過", f"{len(conflicts)} 個名稱的數字不同：" + "、".join(c["label"] for c in conflicts[:8])
    elif compared == 0 and not BARE.findall(tb):
        result, summary = "無法核驗", "兩份文件沒有可以對照的數字（名稱加數字的寫法）"
    else:
        result, summary = "通過", f"對照了 {compared} 個名稱的數字，沒有不同"
    if only_b and result != "無法核驗":
        summary += f"。另外有 {len(only_b)} 個數字只出現在第二份：" + "、".join(only_b[:8])
    out = {"check": "跨文件一致性", "result": result, "summary": summary, "conflicts": conflicts, "only_in_b": only_b[:20],
           "compared": compared, "version_a": version_a, "version_b": version_b}
    return out


RESULT_CHAPTER = re.compile(r"摘要|abstract|方法|實驗|結果|分析|討論|結論", re.I)
NOT_RESULT_BEFORE = re.compile(r"(例[：:]\s*[^\n|]*|[A-Za-z]\s?v?|BY\s|版本\s?)$")
NOT_RESULT_AFTER = re.compile(r"\s?(公分|cm|pt|倍|頁|字|行|版)")


def notebook_pool(project_id, stage, exclude=None):
    """同一個專題階段裡，每個成果最新的 ipynb 版本的輸出數字。"""
    pool, used = set(), []
    rows = db.query("SELECT v.id, v.deliverable_id, f.original_name, f.rel_path FROM deliverable_versions v"
                    " JOIN deliverables d ON d.id=v.deliverable_id JOIN stages s ON s.id=d.stage_id"
                    " JOIN files f ON f.id=v.file_id WHERE s.project_id=? AND s.stage=? AND d.status<>'已取消'"
                    " AND lower(f.original_name) LIKE '%.ipynb' ORDER BY v.version_no DESC", (project_id, stage))
    seen = set()
    for r in rows:
        if r["deliverable_id"] in seen or r["id"] == exclude:
            continue
        seen.add(r["deliverable_id"])
        used.append(r["id"])
        try:
            nb = json.loads(db.file_path(r["rel_path"]).read_bytes().decode("utf-8"))
        except Exception:  # noqa: BLE001  讀不到的 ipynb 不當成有數字
            continue
        for cell in nb.get("cells", []):
            for o in cell.get("outputs", []):
                txt = "".join(o.get("text") or o.get("data", {}).get("text/plain") or "")
                for tok in re.findall(r"\d+\.\d+", txt):
                    pool.add(tok)
                    for k in (1, 2, 3, 4):
                        pool.add(f"{round(float(tok), k):.{k}f}")
    return pool, used


def numbers_vs_notebook(version_id, record=True):
    """報告的結果數字是否出現在 ipynb 輸出（移植舊版程式核驗警告到新核心）。"""
    from core import ingest
    v = db.query("SELECT d.project_id, s.stage FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id"
                 " JOIN stages s ON s.id=d.stage_id WHERE v.id=?", (version_id,))
    if not v:
        raise RuleViolation("找不到成果版本。")
    pool, used = notebook_pool(v[0]["project_id"], v[0]["stage"], exclude=version_id)
    secs = [dict(x) for x in ingest.build_sections(version_id)] or [{"title": "全文", "text": _text(version_id)}]
    if not any(RESULT_CHAPTER.search(c.get("title") or "") for c in secs):
        secs = [{**c, "title": f"{c.get('title') or '全文'}（沒有章節標題，全部檢查）", "all": True} for c in secs]
    if not pool:
        result, summary, missing = "無法核驗", "這個階段還沒有 ipynb 成果（或輸出裡沒有數字），無法比對", []
    else:
        missing = []
        for c in secs:
            if not c.get("all") and not RESULT_CHAPTER.search(c.get("title") or ""):
                continue
            for m in BARE.finditer(c["text"]):
                tok = m.group(0)
                before, after = c["text"][max(0, m.start() - 12): m.start()], c["text"][m.end(): m.end() + 4]
                if NOT_RESULT_BEFORE.search(before) or NOT_RESULT_AFTER.match(after):
                    continue
                if not (_num_forms(tok) & pool):
                    missing.append(f"{tok.strip()}（{c.get('title')}）")
        missing = list(dict.fromkeys(missing))
        result = "不通過" if missing else "通過"
        summary = ("以下數字在 ipynb 輸出中找不到，請確認來源：" + "、".join(missing[:15])) if missing else \
            "摘要、方法、結果、結論章節中的小數與百分比都能在 ipynb 輸出中找到"
    out = {"check": "數字與ipynb輸出", "result": result, "summary": summary, "missing": missing[:30], "notebook_versions": used}
    if record:
        deliverables.add_verification(version_id, "數字與ipynb輸出", result,
                                      json.dumps({"summary": summary, "notebook_versions": used}, ensure_ascii=False))
    return out


# ---------- 文獻查證 ----------
REF_HEAD = re.compile(r"^\s*(參考文獻|參考資料|references|bibliography)\s*$", re.I | re.M)
CITE_EN = re.compile(r"([A-Z][A-Za-z\-']+)(?:\s+et\s+al\.?)?(?:\s*(?:&|and)\s*[A-Z][A-Za-z\-']+)?\s*,?\s*\(?((?:19|20)\d{2})[a-z]?\)?")
CITE_ZH = re.compile(r"([一-鿿]{2,4})(?:等人|等)?\s*[（(]\s*((?:19|20)\d{2})\s*[)）]")
CITE_ZH2 = re.compile(r"[（(]\s*([一-鿿]{2,4})(?:等人|等)?\s*[，,]\s*((?:19|20)\d{2})\s*[)）]")
NUMBERED = re.compile(r"\[(\d{1,3})(?:\s*[,，\-–]\s*\d{1,3})*\]")
NOT_AUTHOR = {"The", "In", "This", "Table", "Figure", "Fig", "Version", "Python", "Chapter", "Section", "January", "February",
              "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"}
EXISTENCE = "無法判定"
EXISTENCE_NOTE = "文獻是否真實存在、內容是否支持論點需要查詢外部資料庫。目前沒有連網，也沒有授權的查詢服務，所以不判斷，請自行查證"


def split_references(text):
    """回傳 (內文, 參考文獻清單的每一筆)。"""
    m = None
    for m in REF_HEAD.finditer(text or ""):
        pass  # 取最後一個「參考文獻」標題（目錄裡也可能出現）
    if not m:
        return text or "", []
    body, ref = text[:m.start()], text[m.end():]
    # file_reader._docx appends table rows after all paragraphs. They must
    # never become part of the bibliography or a Crossref lookup title.
    ref = re.split(r"(?m)^\[表格 [0-9]+\]\s*$", ref, maxsplit=1)[0]
    entries, cur = [], ""
    for ln in ref.splitlines():
        s = ln.strip()
        if not s:
            if cur:
                entries.append(cur.strip())
                cur = ""
            continue
        new_entry = bool(re.match(r"^(\[\d+\]|\d+\.\s|[A-Z][A-Za-z\-']+,|[一-鿿]{2,4}[（(，,]|[一-鿿]{2,4}\s*[（(]?(19|20)\d{2})", s))
        if new_entry and cur:
            entries.append(cur.strip())
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        entries.append(cur.strip())
    return body, [e for e in entries if len(e) >= 8]


def citations(body):
    out = {}
    for rx in (CITE_EN, CITE_ZH, CITE_ZH2):
        for a, y in rx.findall(body):
            if a in NOT_AUTHOR:
                continue
            out.setdefault((a, y), 0)
            out[(a, y)] += 1
    return out


def _entry_key(e):
    """參考文獻一筆的第一作者與年份。"""
    y = re.search(r"((?:19|20)\d{2})", e)
    m = re.match(r"^\s*(?:\[\d+\]\s*|\d+\.\s*)?([A-Z][A-Za-z\-']+|[一-鿿]{2,4})", e)
    return (m.group(1) if m else None), (y.group(1) if y else None)


def literature(version_id, record=True):
    text = _text(version_id)
    body, entries = split_references(text)
    cited = citations(body)
    numbered = sorted({int(n) for g in NUMBERED.finditer(body) for n in re.findall(r"\d+", g.group(0))})
    keys = [_entry_key(e) for e in entries]
    by_author = {}
    for (a, y), e in zip(keys, entries):
        if a:
            by_author.setdefault(a, []).append((y, e))
    missing, year_mismatch = [], []
    for (a, y) in sorted(cited):
        cands = by_author.get(a) or [(yy, e) for yy, e in zip([k[1] for k in keys], entries) if a in e]
        if not cands:
            missing.append(f"{a}（{y}）")
        elif y not in {c[0] for c in cands} and not any(y in c[1] for c in cands):
            year_mismatch.append(f"{a}：內文 {y}，參考文獻 {'、'.join(sorted({c[0] or '無年份' for c in cands}))}")
    unused = []
    if numbered:
        unused = [f"[{i}]" for i in range(1, len(entries) + 1) if i not in numbered]
        missing += [f"[{n}]" for n in numbered if n > len(entries)]
    else:
        for (a, y), e in zip(keys, entries):
            if a and not any(ca == a for ca, _ in cited) and a not in body:
                unused.append(e[:40])
    items = [{"entry": e[:200], "first_author": k[0], "year": k[1], "existence": EXISTENCE} for k, e in zip(keys, entries)]
    if not entries and not cited and not numbered:
        result, summary = "無法核驗", "沒有找到內文引用或參考文獻清單"
    elif not entries:
        result, summary = "不通過", f"內文有 {len(cited) + len(numbered)} 處引用，但找不到參考文獻清單（標題要寫「參考文獻」或 References）"
    elif missing or year_mismatch or unused:
        parts = []
        if missing:
            parts.append("內文有引用、參考文獻找不到：" + "、".join(missing[:10]))
        if year_mismatch:
            parts.append("年份不一致：" + "、".join(year_mismatch[:5]))
        if unused:
            parts.append("參考文獻有列、內文沒有引用：" + "、".join(unused[:8]))
        result, summary = "不通過", "。".join(parts)
    else:
        result, summary = "通過", f"內文引用 {len(cited) + len(numbered)} 處都能對應到參考文獻 {len(entries)} 筆"
    out = {"check": "文獻對照", "result": result, "summary": summary, "missing": missing, "year_mismatch": year_mismatch,
           "unused": unused, "entries": items, "existence": EXISTENCE, "existence_note": EXISTENCE_NOTE}
    if record:
        deliverables.add_verification(version_id, "文獻對照", result, json.dumps({"summary": summary}, ensure_ascii=False))
        if entries:
            deliverables.add_verification(version_id, "文獻真實性", "無法核驗", EXISTENCE_NOTE)
    return out


def run_all(version_id, compare_with=None):
    """一次跑完這個版本適用的程式核驗。compare_with：要對照的另一個版本（例如簡報）。"""
    from core import table_checks  # D6c：表格加總與跨文件表格一致性
    out = [literature(version_id), numbers_vs_notebook(version_id), table_checks.totals(version_id)]
    if compare_with:
        out.append(consistency(version_id, compare_with))
        out.append(table_checks.table_consistency(version_id, compare_with))
    return out


def latest_pair(project_id, stage):
    """同一個階段最新的報告（docx、pdf、文字）與最新的簡報（pptx）。找不到其中一個時回傳 None。"""
    rows = db.query("SELECT v.id, v.deliverable_id, v.version_no, lower(coalesce(f.original_name, '')) AS fn FROM deliverable_versions v"
                    " JOIN deliverables d ON d.id=v.deliverable_id JOIN stages s ON s.id=d.stage_id"
                    " LEFT JOIN files f ON f.id=v.file_id WHERE s.project_id=? AND s.stage=? AND d.status<>'已取消'"
                    " ORDER BY v.id DESC", (project_id, stage))
    report = next((r["id"] for r in rows if r["fn"].endswith((".docx", ".pdf", ".txt", ".md")) or r["fn"] == ""), None)
    slides = next((r["id"] for r in rows if r["fn"].endswith(".pptx")), None)
    return (report, slides) if report and slides else None
