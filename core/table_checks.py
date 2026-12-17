"""表格數字核驗（D6c）。只用程式規則，不呼叫模型、不連網。

只核驗可以可靠判斷的關係，其餘一律「無法核驗」並寫原因，不推測：
- 表格加總：第一欄是「小計、合計、總計、總和、共計、Total、Subtotal、Sum」的列，同一欄往上的數值列加總要相等
  - 小計：從上一個小計（或表頭）之後到這一列。合計、總計：全部非小計的數值列（有小計時也接受等於各小計相加）
  - 同一欄要全部能讀成數字、單位相同（千分位、全形數字、常見單位、萬與億的倍數都會處理），有空白、文字、單位不同、
    合併儲存格（同一個儲存格跨列）時，那一欄是無法核驗
  - 百分比欄：合計是 100% 時才核對各列加總約等於 100（容許四捨五入誤差），合計不是 100% 時可能是平均或比率，無法核驗
  - 容許誤差：整數欄必須完全相等。有小數、百分比或萬億倍數時，依最多的小數位數，每列容許半個最小單位的四捨五入誤差
- 跨文件表格一致性：兩份文件的表格中，列名稱與欄名稱都相同的儲存格，數值（同單位）要相同。對不到相同名稱時無法核驗
支援 Word（docx，有追蹤修訂時讀全部接受後的內容）、PowerPoint（pptx 的表格）、Markdown 或純文字的 | 表格。
"""
import io
from decimal import Decimal
from core.tx import transaction
import json
import re
import unicodedata

import db
from core import deliverables
from core.tx import RuleViolation

TOTAL = re.compile(r"^(合計|總計|總和|共計|總數|total|grand\s*total|sum)$", re.I)
SUBTOTAL = re.compile(r"^(小計|subtotal)$", re.I)
UNITS = {"元": 1, "人": 1, "件": 1, "次": 1, "份": 1, "個": 1, "筆": 1, "名": 1, "項": 1, "天": 1, "小時": 1, "分鐘": 1,
         "秒": 1, "分": 1, "萬": 10_000, "萬元": 10_000, "千": 1_000, "千元": 1_000, "億": 100_000_000, "億元": 100_000_000}
NUMBER = re.compile(r"^([-−]?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(%|％|[一-鿿]{1,2})?$")


def parse_number(text):
    """讀一個儲存格的數字。回傳 {value, unit, percent, decimals}，讀不出來回傳 None（不推測）。"""
    t = unicodedata.normalize("NFKC", (text or "").strip()).replace(" ", "")
    if not t:
        return None
    m = NUMBER.match(t)
    if not m:
        return None
    sign, whole, frac, unit = m.groups()
    unit = unit or ""
    if len(whole.replace(",", "")) + len(frac or "") > 15:
        return None  # 超過可靠顯示精度，不猜測
    if unit in ("%", "％"):
        return {"value": float(sign.replace("−", "-") + whole.replace(",", "") + (frac or "")), "unit": "%", "percent": True,
                "decimals": len(frac) - 1 if frac else 0, "scale": 1}
    if unit and unit not in UNITS:
        return None
    scale = UNITS.get(unit, 1)
    norm = "元" if unit.endswith("元") else ("" if unit in ("萬", "千", "億", "") else unit)
    v = Decimal(sign.replace("−", "-") + whole.replace(",", "") + (frac or ""))
    return {"value": float(v * scale), "unit": norm, "percent": False, "decimals": len(frac) - 1 if frac else 0, "scale": scale}


# ---------- 讀表格 ----------
def _docx_tables(data):
    """讀 Word 表格。合併儲存格看 XML：w:gridSpan（跨欄）與 w:vMerge（跨列），涉及的位置都標成合併。"""
    from docx import Document
    from docx.oxml.ns import qn
    from file_reader import docx_view
    doc = Document(io.BytesIO(docx_view(data)))
    out = []
    for ti, t in enumerate(doc.tables, 1):
        rows, merged = [], set()
        for ri, tr in enumerate(t._tbl.tr_lst):
            cells, ci = [], 0
            for tc in tr.tc_lst:
                pr = tc.tcPr
                span = 1
                vmerge = False
                if pr is not None:
                    gs = pr.find(qn("w:gridSpan"))
                    if gs is not None:
                        span = int(gs.get(qn("w:val")) or 1)
                    vmerge = pr.find(qn("w:vMerge")) is not None
                text = "".join(x.text or "" for x in tc.iter(qn("w:t"))).strip()
                for k in range(span):
                    cells.append(text if k == 0 else "")
                    if span > 1 or vmerge:
                        merged.add((ri, ci + k))
                ci += span
            rows.append(cells)
        out.append({"name": f"表 {ti}", "rows": rows, "merged": merged})
    return out


def _pptx_tables(data):
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    out = []
    for si, slide in enumerate(prs.slides, 1):
        for shape in slide.shapes:
            if getattr(shape, "has_table", False) and shape.has_table:
                rows, merged = [], set()
                for ri, row in enumerate(shape.table.rows):
                    cells = []
                    for ci, cell in enumerate(row.cells):
                        if cell.is_spanned or cell.is_merge_origin:
                            merged.add((ri, ci))
                        cells.append(cell.text.strip())
                    rows.append(cells)
                out.append({"name": f"第 {si} 頁的表格", "rows": rows, "merged": merged})
    return out


def _text_tables(text):
    out, cur = [], []
    for line in (text or "").splitlines() + [""]:
        s = line.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 3:
            if re.fullmatch(r"\|[\s:\-|]+\|", s):
                continue  # Markdown 的分隔列
            cur.append([c.strip() for c in s.strip("|").split("|")])
        elif cur:
            out.append({"name": f"表 {len(out) + 1}", "rows": cur, "merged": set()})
            cur = []
    return out


def tables(version_id):
    v = db.query("SELECT v.text_content, f.rel_path, f.original_name FROM deliverable_versions v LEFT JOIN files f ON f.id=v.file_id"
                 " WHERE v.id=?", (version_id,))
    if not v:
        raise RuleViolation("找不到成果版本。")
    v = v[0]
    if not v["rel_path"]:
        return _text_tables(v["text_content"])
    name = (v["original_name"] or "").lower()
    data = db.file_path(v["rel_path"]).read_bytes()
    if name.endswith(".docx"):
        return _docx_tables(data)
    if name.endswith(".pptx"):
        return _pptx_tables(data)
    if name.endswith((".md", ".txt")):
        return _text_tables(data.decode("utf-8", errors="replace"))
    return []


# ---------- 加總 ----------
def _check_column(tb, ci, header, data_rows, total_rows):
    """一欄的加總核驗。回傳 (結果清單, 無法核驗原因)。"""
    rows = tb["rows"]
    label = header[ci] if ci < len(header) and header[ci] else f"第 {ci + 1} 欄"
    used = [r for r in data_rows + [t for t, _ in total_rows]]
    if any((r, ci) in tb["merged"] for r in used):
        return [], f"{label}：有合併儲存格，無法確定每列的數值"
    vals = {}
    for r in used:
        cell = rows[r][ci] if ci < len(rows[r]) else ""
        n = parse_number(cell)
        if n is None:
            return [], f"{label}：第 {r + 1} 列「{cell or '空白'}」不是可以加總的數字"
        vals[r] = n
    units = {(vals[r]["unit"], vals[r]["percent"]) for r in used}
    if len(units) > 1:
        return [], f"{label}：單位不一致，無法確定能不能相加"
    percent = next(iter(units))[1]
    decimals = max(vals[r]["decimals"] for r in used)
    scale = max(vals[r]["scale"] for r in used)
    out = []
    for t, kind in total_rows:
        if kind == "合計":
            group = [r for r in data_rows if r < t]
        else:
            group = [r for r in data_rows if _prev_sub(total_rows, t) < r < t]
        if not group:
            return out, f"{label}：第 {t+1} 列沒有可確認的加總範圍"
        expect = sum(vals[r]["value"] for r in group)
        got = vals[t]["value"]
        # 整數而且沒有萬、億等倍數時必須完全相等。有小數、百分比或倍數時，每列容許半個最小單位的四捨五入誤差
        exact = decimals == 0 and not percent
        tol = 1e-9 if exact else 0.5 * 10 ** (-decimals) * len(group) * min(vals[r]["scale"] for r in group+[t]) + 1e-9
        if percent and got != 100:
            return [], f"{label}：百分比欄的{rows[t][0]}不是 100%，可能是平均或比率，無法確定運算關係"
        ok = abs(expect - got) <= tol
        out.append({"column": label, "unit": vals[t]["unit"], "row": rows[t][0], "expected": round(expect, 6), "got": got, "ok": ok,
                    "rows": [r + 1 for r in group]})
    return out, None


def _prev_sub(total_rows, t):
    prev = [s for s, k in total_rows if k == "小計" and s < t]
    return max(prev) if prev else 0


def check_table(tb):
    """一個表格的加總核驗。回傳 {table, result, checks, uncheckable}。"""
    rows = [r for r in tb["rows"]]
    if len(rows) < 3:
        return {"table": tb["name"], "result": "無法核驗", "checks": [], "uncheckable": ["列數太少"]}
    header = rows[0]
    totals = []
    for ri, r in enumerate(rows[1:], 1):
        first = unicodedata.normalize("NFKC", (r[0] if r else "")).replace(" ", "")
        if SUBTOTAL.match(first):
            totals.append((ri, "小計"))
        elif TOTAL.match(first):
            totals.append((ri, "合計"))
    if not totals:
        return {"table": tb["name"], "result": "無法核驗", "checks": [],
                "uncheckable": ["沒有小計、合計或總計列，無法確定欄位的運算關係"]}
    total_idx = {t for t, _ in totals}
    data_rows = [ri for ri in range(1, len(rows)) if ri not in total_idx]
    width = max(len(r) for r in rows)
    checks, uncheckable = [], []
    for ci in range(1, width):
        if all(parse_number(rows[t][ci] if ci < len(rows[t]) else "") is None for t, _ in totals):
            if any(ci<len(rows[r]) and parse_number(rows[r][ci]) for r in data_rows):
                uncheckable.append(f"第 {ci+1} 欄缺少可辨識的合計數字")
            continue
        res, why = _check_column(tb, ci, header, data_rows, totals)
        if why:
            uncheckable.append(why)
        checks += res
    if any(r>totals[-1][0] for r in data_rows):
        uncheckable.append("合計後仍有未核對的資料列")
    if not checks and not uncheckable:
        uncheckable.append("缺少可辨識的數值欄位")
    if any(not c["ok"] for c in checks):
        result = "不通過"
    elif checks and not uncheckable:
        result = "通過"
    else:
        result = "無法核驗"
    return {"table": tb["name"], "result": result, "checks": checks, "uncheckable": uncheckable}


def _totals(version_id):
    """成果版本裡所有表格的加總核驗。"""
    tbs = tables(version_id)
    per = [check_table(t) for t in tbs]
    bad = [c for p in per for c in p["checks"] if not c["ok"]]
    checked = sum(len(p["checks"]) for p in per)
    if not tbs:
        result, summary = "無法核驗", "沒有找到表格"
    elif bad:
        result = "不通過"
        summary = f"{len(bad)} 個加總對不上：" + "、".join(f"{c['column']}的{c['row']}寫 {c['got']:g}，加起來是 {c['expected']:g}"
                                                         for c in bad[:5])
    elif checked and any(t["uncheckable"] for t in per):
        result, summary = "無法核驗", f"已核對 {checked} 個加總，部分欄位無法判定"
    elif checked:
        result, summary = "通過", f"核對了 {checked} 個加總，都正確"
    else:
        result, summary = "無法核驗", "表格沒有可以可靠判斷的加總關係"
    reasons = [w for p in per for w in p["uncheckable"]]
    if reasons and result != "無法核驗":
        summary += f"。另外 {len(reasons)} 處無法核驗：" + "、".join(reasons[:3])
    elif reasons:
        summary += "：" + "、".join(reasons[:3])
    out = {"check": "表格加總", "result": result, "summary": summary, "tables": per, "checked": checked}
    return out


def _cells(version_id):
    out, unknown = {}, []
    for tb in tables(version_id):
        header, *rows = tb["rows"] or [[]]
        if not rows:
            unknown.append(tb["name"]+"：沒有資料列")
        for ri,r in enumerate(rows,1):
            label=unicodedata.normalize("NFKC",r[0] if r else "").strip()
            for ci in range(1,max(len(header),len(r))):
                col=unicodedata.normalize("NFKC",header[ci] if ci<len(header) else "").strip()
                raw=r[ci] if ci<len(r) else ""
                n=parse_number(raw)
                if not label or not col or not n or any(pos in tb["merged"] for pos in [(ri,ci),(ri,0),(0,ci)]):
                    unknown.append(f"{tb['name']} 第 {ri+1} 列第 {ci+1} 欄缺值、合併或無法判讀")
                    continue
                out.setdefault((label,col),[]).append((n,raw))
    return out,unknown


def _compare(version_a,version_b):
    if version_a==version_b:
        raise RuleViolation("要比較兩個不同的版本。")
    owners=db.query("SELECT DISTINCT d.project_id FROM deliverable_versions v JOIN deliverables d ON d.id=v.deliverable_id WHERE v.id IN (?,?)",(version_a,version_b))
    if len(owners)!=1:
        raise RuleViolation("只能比較同一個專題的成果。")
    ca,ua=_cells(version_a)
    cb,ub=_cells(version_b)
    skipped=["A · "+x for x in ua]+["B · "+x for x in ub]
    conflicts,matched=[],[]
    for key in sorted(ca.keys()|cb.keys()):
        a,b=ca.get(key,[]),cb.get(key,[])
        name="／".join(key)
        if not a or not b:
            skipped.append(name+"：另一份文件缺少對應欄列")
            continue
        if len(a)!=1 or len(b)!=1:
            skipped.append(f"{name}：同名數值有 {len(a)} 與 {len(b)} 筆，無法唯一配對")
            continue
        (x,left),(y,right)=a[0],b[0]
        item=dict(row=key[0],column=key[1],a=[left],b=[right])
        if x["unit"]!=y["unit"]:
            skipped.append(f"{name}：單位不同或缺漏（{left}、{right}）")
        elif x["value"]!=y["value"]:
            conflicts.append(item)
        else:
            matched.append(item)
    compared=len(matched)+len(conflicts)
    if conflicts:
        result,summary="不通過",f"{len(conflicts)} 個數值不一致"
    elif skipped or not compared:
        result,summary="無法核驗",f"僅能確認 {compared} 格相符，另有無法配對或判讀的範圍"
        if not skipped:
            skipped.append("找不到可唯一配對的數值")
    else:
        result,summary="通過",f"可唯一配對的 {compared} 格相符"
    return dict(check="跨文件表格一致性",result=result,summary=summary,conflicts=conflicts,
                matched=matched,uncheckable=skipped,compared=compared,version_a=version_a,version_b=version_b)


def _once(name,versions,compute,record):
    if not record:
        return compute(*versions)
    # 同版、同核驗方法及同一比較目標共用結果。先前 D6c 不完整的證據保留供追溯。
    with transaction() as c:
        for row in c.execute("SELECT evidence FROM verifications WHERE version_id=? AND check_name=? ORDER BY id DESC",
                             (versions[0],name)):
            try:
                data=json.loads(row[0])
            except (TypeError,ValueError):
                continue
            if not isinstance(data,dict) or data.get("algorithm")!="table-004":
                continue
            if len(versions)==1 or (data["version_a"],data["version_b"])==versions:
                return data
            if (data["version_b"],data["version_a"])==versions:
                data["version_a"],data["version_b"]=versions
                for item in data["matched"]+data["conflicts"]:
                    item["a"],item["b"]=item["b"],item["a"]
                data["uncheckable"]=[{"A":"B","B":"A"}.get(x[0],x[0])+x[1:] if x[1:4]==" · " else x for x in data["uncheckable"]]
                return data
        data=compute(*versions)
        data["algorithm"]="table-004"
        for vid in versions:
            deliverables.add_verification(vid,name,data["result"],json.dumps(data,ensure_ascii=False),conn=c)
        return data


def totals(version_id,record=True):
    return _once("表格加總",(version_id,),_totals,record)


def table_consistency(version_a,version_b,record=True):
    return _once("跨文件表格一致性",(version_a,version_b),_compare,record)
