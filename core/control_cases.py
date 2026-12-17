"""核驗偵錯率的控制實驗（D6a）。

每個案例在自己獨立的專題（資料來源標為「控制」）裡建立真的檔案，呼叫實際的程式核驗函式，再把核驗結果和預先寫好的
預期比對。預期只用來判斷對錯，不會餵給核驗函式，所以結果是實際偵測，不是植入正確答案。
目前沒有核驗能力的錯誤種類照樣列出，標成「無核驗能力」，在整體偵錯率裡算成沒有偵測到，不從分母拿掉。

結果只代表「程式核驗在已知錯誤的情境下抓不抓得到」，不是實際使用的成效。
"""
import io
import json
import platform

import db

EXPERIMENT = "D6-CTRL-002"   # 案例或判斷方式改變時換編號，舊結果不和新結果混在一起。D6-CTRL-002 保留原樣
LATEST = "D6-CTRL-004"
PREVIOUS = "D6-CTRL-003"       # D6c：加上表格加總與跨文件表格一致性，另外有「應回報無法核驗」的案例
CASES = [
    # id, 種類, 核驗方式, 是否植入錯誤, 說明
    ("E01", "文獻引用缺漏", "文獻對照", True, "內文引用 Lee (2018)，參考文獻沒有這筆"),
    ("E02", "引用年份不一致", "文獻對照", True, "內文寫 Smith (2019)，參考文獻是 2020"),
    ("E03", "引用正確（對照組）", "文獻對照", False, "內文與參考文獻一致"),
    ("E04", "Word 與簡報數據不一致", "跨文件一致性", True, "報告準確率 87.3%，簡報 85.1%"),
    ("E05", "Word 與簡報一致（對照組）", "跨文件一致性", False, "報告與簡報都是 87.3%"),
    ("E06", "報告數字與 ipynb 輸出不一致", "數字與ipynb輸出", True, "報告寫 87.3%，ipynb 輸出 0.851"),
    ("E07", "報告數字與 ipynb 輸出一致（對照組）", "數字與ipynb輸出", False, "報告 87.3%，ipynb 輸出 0.873"),
    ("E08", "成果檔案內容被改過", "成果完整性", True, "上傳後檔案內容被替換"),
    ("E09", "成果檔案不見", "成果完整性", True, "上傳後檔案被刪除"),
    ("E10", "成果檔案完整（對照組）", "成果完整性", False, "檔案沒有變動"),
    ("E11", "表格內數字不一致", "表格加總", True, "表格各列 10、20，合計列寫 40"),
    ("E12", "表格數字一致（對照組）", "表格加總", False, "表格各列 10、20，合計列 30"),
]
UNSUPPORTED = {"表格加總": "目前沒有核對表格內加總或欄位關係的程式核驗，只比對跨文件與 ipynb 的數字"}

CASES_003 = [c for c in CASES if c[0] not in ("E11", "E12")] + [
    ("E11", "表格內數字不一致", "表格加總", True, "表格各列 10、20，合計列寫 40"),
    ("E12", "表格數字一致（對照組）", "表格加總", False, "表格各列 10、20，合計列 30"),
    ("E13", "表格沒有合計列", "表格加總", None, "只有各列數字，沒有合計，無法確定運算關係"),
    ("E14", "千分位、小計與總計都正確（對照組）", "表格加總", False, "1,200＋3,400＝4,600，小計與總計都對"),
    ("E15", "百分比欄合計不是 100%", "表格加總", None, "百分比欄最後一列寫平均 25%，不是加總"),
    ("E16", "數值欄有合併儲存格", "表格加總", None, "兩列共用一個數值儲存格"),
    ("E17", "小計錯誤", "表格加總", True, "小計寫 5,000，實際是 4,600"),
    ("E18", "Word 與簡報表格數字不一致", "跨文件表格一致性", True, "報告表格 A 組 120 人，簡報表格 A 組 102 人"),
    ("E19", "Word 與簡報表格數字一致（對照組）", "跨文件表格一致性", False, "兩邊表格都是 120 人"),
]
CASES_004 = CASES_003 + [
    ("E20", "單位不相容", "跨文件表格一致性", None, "10 元與 10 人不可視為相同"),
    ("E21", "同名多筆", "跨文件表格一致性", None, "同名列有 10、20 及 10、30，無法唯一配對"),
    ("E22", "部分可核對", "表格加總", None, "一欄正確，一欄有缺值"),
    ("E23", "合理換算", "跨文件表格一致性", False, "1 萬元等於 10000 元"),
    ("E24", "另一份文件缺欄", "跨文件表格一致性", None, "缺少金額欄"),
    ("E25", "總計漏列", "表格加總", True, "小計之後新增的資料也須納入總計"),
]
EXPERIMENTS = {"D6-CTRL-002": (CASES, UNSUPPORTED), PREVIOUS: (CASES_003, {}), LATEST: (CASES_004, {})}


def _docx(paragraphs, table=None):
    from docx import Document
    d = Document()
    for p in paragraphs:
        d.add_paragraph(p)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for i, row in enumerate(table):
            for j, cell in enumerate(row):
                t.cell(i, j).text = str(cell)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _pptx(lines):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "結果"
    box = s.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(3)).text_frame
    box.text = "\n".join(lines)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _docx_table(rows, merge=None):
    from docx import Document
    d = Document()
    d.add_paragraph("結果")
    t = d.add_table(rows=len(rows), cols=len(rows[0]))
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            t.cell(i, j).text = str(cell)
    if merge:
        (r1, c1), (r2, c2) = merge
        keep = t.cell(r1, c1).text
        t.cell(r1, c1).merge(t.cell(r2, c2)).text = keep
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _pptx_table(rows):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "結果"
    t = s.shapes.add_table(len(rows), len(rows[0]), Inches(1), Inches(2), Inches(8), Inches(2)).table
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            t.cell(i, j).text = str(cell)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


TABLES = {
    "E22": dict(rows=[["組","人數","金額"],["甲","10","缺"],["乙","20","3"],["合計","30","5"]]),
    "E25": dict(rows=[["組","人數"],["甲","10"],["小計","10"],["乙","20"],["總計","10"]]),
    "E11": dict(rows=[["項目", "人數"], ["甲", "10"], ["乙", "20"], ["合計", "40"]]),
    "E12": dict(rows=[["項目", "人數"], ["甲", "10"], ["乙", "20"], ["合計", "30"]]),
    "E13": dict(rows=[["項目", "人數"], ["甲", "10"], ["乙", "20"], ["丙", "30"]]),
    "E14": dict(rows=[["項目", "金額"], ["甲", "1,200"], ["乙", "3,400"], ["小計", "4,600"], ["丙", "400"], ["小計", "400"],
                      ["總計", "5,000"]]),
    "E15": dict(rows=[["項目", "比例"], ["甲", "20%"], ["乙", "30%"], ["合計", "25%"]]),
    "E16": dict(rows=[["項目", "人數"], ["甲", "10"], ["乙", "10"], ["合計", "20"]], merge=((1, 1), (2, 1))),
    "E17": dict(rows=[["項目", "金額"], ["甲", "1,200"], ["乙", "3,400"], ["小計", "5,000"], ["總計", "4,600"]]),
}


def _ipynb(output):
    nb = {"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [
        {"cell_type": "code", "execution_count": 1, "metadata": {}, "source": ["print(acc)"],
         "outputs": [{"output_type": "stream", "name": "stdout", "text": [output]}]}]}
    return json.dumps(nb).encode("utf-8")


def _project(case_id):
    from core import datasource
    pid = db.create_project("控制實驗課程", f"控制案例 {case_id}", "（虛構）授課教師", "個人", "", "期末", {"期末": "2027-01-15"})
    datasource.set_source(pid, "控制", basis="控制實驗", reason=f"{EXPERIMENT} {case_id}", by="控制實驗")
    db.replace_tasks(pid, "期末", [{"code": "T1", "name": "控制任務", "criteria": "- 控制"}])
    return pid, db.list_tasks(pid, "期末")[0]["id"]


def _version(task_id, name, data, filename):
    from core import jobs, review_flow
    return jobs.get(review_flow.submit(task_id, name, data=data, filename=filename, run=False))["payload"]["version_id"]


def _run_case(case, unsupported):
    from core import deliverables, doc_checks
    cid, kind, check, has_error, note = case
    if check in unsupported:
        return {"actual": "無核驗能力", "flagged": False, "supported": False, "evidence": unsupported[check]}
    pid, tid = _project(cid)
    if check == "文獻對照":
        body = {"E01": ["文獻探討", "Lee (2018) 提出看法。", "參考文獻", "Smith, J. (2020). A study. Journal."],
                "E02": ["文獻探討", "Smith (2019) 指出。", "參考文獻", "Smith, J. (2020). A study. Journal."],
                "E03": ["文獻探討", "Smith (2020) 指出。", "參考文獻", "Smith, J. (2020). A study. Journal."]}[cid]
        v = _version(tid, "報告", _docx(body), "report.docx")
        r = doc_checks.literature(v, record=False)
    elif check == "跨文件一致性":
        slide = {"E04": ["準確率：85.1%", "樣本數 120 份"], "E05": ["準確率：87.3%", "樣本數 120 份"]}[cid]
        a = _version(tid, "報告", _docx(["結果", "準確率為 87.3%，樣本數為 120 份。"]), "report.docx")
        b = _version(tid, "簡報", _pptx(slide), "slides.pptx")
        r = doc_checks.consistency(a, b, record=False)
    elif check == "數字與ipynb輸出":
        out = {"E06": "acc = 0.851\n", "E07": "acc = 0.873\n"}[cid]
        _version(tid, "程式", _ipynb(out), "model.ipynb")
        v = _version(tid, "報告", _docx(["結果", "模型的準確率為 87.3%。"]), "report.docx")
        r = doc_checks.numbers_vs_notebook(v, record=False)
    elif check == "表格加總":
        from core import table_checks
        v = _version(tid, "報告", _docx_table(**TABLES[cid]), "report.docx")
        r = table_checks.totals(v, record=False)
    elif check == "跨文件表格一致性":
        from core import table_checks
        rows = [["組別", "人數"], ["A 組", "120"], ["B 組", "80"]]
        slide = [["組別", "人數"], ["A 組", "102" if cid == "E18" else "120"], ["B 組", "80"]]
        if cid in ("E20","E23"):
            left,right=("10 元","10 人") if cid=="E20" else ("1 萬元","10000 元")
            rows,slide=([["組","數量"],["甲",v]] for v in (left,right))
        if cid=="E21":
            rows,slide=([["組","數量"],["甲","10"],["甲",v]] for v in ("20","30"))
        if cid=="E24":
            rows=[["組","人數","金額"],["甲","10","20"]]
            slide=[["組","人數"],["甲","10"]]
        a = _version(tid, "報告", _docx_table(rows), "report.docx")
        b = _version(tid, "簡報", _pptx_table(slide), "slides.pptx")
        r = table_checks.table_consistency(a, b, record=False)
    elif check == "成果完整性":
        v = _version(tid, "報告", _docx(["結果", "準確率為 87.3%。"]), "report.docx")
        rel = db.query("SELECT f.rel_path FROM deliverable_versions v JOIN files f ON f.id=v.file_id WHERE v.id=?", (v,))[0]["rel_path"]
        path = db.file_path(rel)
        if cid == "E08":
            path.write_bytes(_docx(["結果", "準確率為 95.0%。"]))
        elif cid == "E09":
            path.unlink()
        ok, why = deliverables.check_integrity(v)
        r = {"result": "通過" if ok else "不通過", "summary": why or "雜湊值與建立時相同"}
    else:
        raise ValueError(check)
    return {"actual": r["result"], "flagged": r["result"] == "不通過", "supported": True,
            "evidence": r.get("summary") or "", "project_id": pid}


def run(experiment=EXPERIMENT):
    """跑一個實驗的全部案例。只能在隔離的資料夾執行（tools/run_d6_control.py 會建立暫存資料夾）。
    預設是 D6-CTRL-002（原樣保留）。has_error 是 None 的案例預期「無法核驗」，另外統計，不算進偵錯率或誤報率。"""
    if experiment not in EXPERIMENTS:
        raise ValueError(f"沒有這個實驗：{experiment}")
    cases, unsupported = EXPERIMENTS[experiment]
    rows = []
    for case in cases:
        cid, kind, check, has_error, note = case
        res = _run_case(case, unsupported)
        if has_error is None:
            ok = res["supported"] and res["actual"] == "無法核驗"
            rows.append({"experiment": experiment, "case": cid, "kind": kind, "check": check, "note": note,
                         "expected": "應回報無法核驗", "actual": res["actual"], "supported": res["supported"], "detected": None,
                         "false_alarm": (res["actual"] == "不通過") if res["supported"] else None, "correct": ok,
                         "evidence": res["evidence"]})
            continue
        detected = res["supported"] and has_error and res["flagged"]
        false_alarm = res["supported"] and not has_error and res["flagged"]
        rows.append({"experiment": experiment, "case": cid, "kind": kind, "check": check, "note": note,
                     "expected": "應偵測到錯誤" if has_error else "不應報錯", "actual": res["actual"],
                     "supported": res["supported"], "detected": detected if has_error else None,
                     "false_alarm": false_alarm if not has_error else None,
                     "correct": (res["flagged"] == has_error) if res["supported"] else None, "evidence": res["evidence"]})
    planted = [r for r in rows if r["expected"] == "應偵測到錯誤"]
    planted_ok = [r for r in planted if r["supported"]]
    controls = [r for r in rows if r["expected"] == "不應報錯" and r["supported"]]
    caught = sum(1 for r in planted if r["detected"])
    fa = sum(1 for r in controls if r["false_alarm"])

    def pct(n, d):
        return round(n / d * 100, 1) if d else None
    by_kind = {}
    for r in rows:
        k = by_kind.setdefault(r["check"], {"planted": 0, "caught": 0, "controls": 0, "false_alarms": 0, "supported": r["supported"]})
        if r["expected"] == "應偵測到錯誤":
            k["planted"] += 1
            k["caught"] += bool(r["detected"])
        elif r["expected"] == "不應報錯" and r["supported"]:
            k["controls"] += 1
            k["false_alarms"] += bool(r["false_alarm"])
    unc = [r for r in rows if r["expected"] == "應回報無法核驗"]
    return {"experiment": experiment, "data_type": "控制", "run_at": db.now(),
            "uncheckable_cases": {"numerator": sum(1 for r in unc if r["correct"]), "denominator": len(unc),
                                  "note": "預期無法核驗的案例中，程式正確回報無法核驗（沒有自行推測）的數量"},
            "environment": {"python": platform.python_version(), "platform": platform.system(), "model": "不使用模型（程式核驗）"},
            "detection": {"numerator": caught, "denominator": len(planted), "value": pct(caught, len(planted)),
                          "note": "分母是全部植入的錯誤，沒有核驗能力的種類算沒有偵測到"},
            "detection_supported_only": {"numerator": caught, "denominator": len(planted_ok), "value": pct(caught, len(planted_ok)),
                                         "note": "只看目前有核驗能力的種類，和上面分開呈現"},
            "false_alarm": {"numerator": fa, "denominator": len(controls), "value": pct(fa, len(controls)),
                            "note": "對照組（沒有錯誤）被報錯的比例，沒有核驗能力的對照組不算"},
            "unsupported": [{"case": r["case"], "kind": r["kind"], "reason": r["evidence"]} for r in rows if not r["supported"]],
            "by_check": by_kind, "cases": rows,
            "limits": ["只代表程式核驗在已知錯誤情境下的表現，不是實際使用成效", "案例數少，比率只說明方法可行，不能推論到所有文件",
                       "文獻只核對內文引用與參考文獻清單是否對得上，不查證文獻是否存在或是否支持論點"]}
