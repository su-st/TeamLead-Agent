"""Crossref 文獻書目查證（D6a）。

三件事分開：
- 存在：Crossref 有一筆標題高度相符的紀錄才算「找得到」。查不到不代表文獻不存在（很多中文期刊、書籍、學位論文沒有收錄），
  所以查不到時是「無法判定」，不會寫成「找不到」
- 書目：找得到時再比對第一作者與年份，都相符才算「相符」，否則「不符」並列出差異
- 內容是否支持論點：書目服務做不到（需要全文與另外授權），一律「無法判定」
不使用模型、不用模型記憶補答案。
"""
import re
from difflib import SequenceMatcher

FOUND = 0.85      # 標題相似度達到這個值才算找到同一篇
CANDIDATE = 0.5   # 介於兩者之間：列出候選讓組長人工確認


def _norm(t):
    return re.sub(r"[^0-9a-z一-鿿]+", " ", (t or "").lower()).strip()


def _item(it):
    title = (it.get("title") or [""])[0]
    year = None
    for k in ("issued", "published-print", "published-online"):
        parts = (it.get(k) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            year = str(parts[0][0])
            break
    authors = [a.get("family") or a.get("name") or "" for a in it.get("author") or []]
    return {"doi": it.get("DOI"), "title": title, "year": year, "authors": [a for a in authors if a],
            "container": (it.get("container-title") or [""])[0]}


def query_params(q):
    text = " ".join(x for x in (q.get("first_author"), q.get("year"), q.get("title")) if x)
    return {"query.bibliographic": text[:300], "rows": 5}


def judge(q, items):
    """q：{first_author, year, title}。items：Crossref 回傳的 items（None 代表沒有查詢）。"""
    if items is None:
        return {"existence": "無法判定", "bibliographic": "無法判定", "support": "無法判定", "reason": "沒有查詢", "candidates": []}
    cands = []
    for it in items:
        x = _item(it)
        x["title_similarity"] = round(SequenceMatcher(None, _norm(q.get("title")), _norm(x["title"])).ratio(), 3)
        cands.append(x)
    cands.sort(key=lambda x: -x["title_similarity"])
    best = cands[0] if cands else None
    out = {"support": "無法判定", "support_reason": "只有書目資料，無法判斷內容是否支持論點", "candidates": cands[:3]}
    if not best or best["title_similarity"] < FOUND:
        reason = ("Crossref 沒有回傳紀錄" if not best else
                  "有相近的候選，請人工確認" if best["title_similarity"] >= CANDIDATE else "沒有標題相符的紀錄")
        return {**out, "existence": "無法判定", "bibliographic": "無法判定",
                "reason": reason + "。Crossref 沒有收錄不代表文獻不存在"}
    diffs = []
    if q.get("year") and best["year"] and str(q["year"]) != best["year"]:
        diffs.append(f"年份：參考文獻寫 {q['year']}，查到 {best['year']}")
    fa = (q.get("first_author") or "").lower()
    if fa and best["authors"] and not any(fa == a.lower() or fa in a.lower() for a in best["authors"]):
        diffs.append(f"第一作者：參考文獻寫 {q['first_author']}，查到 {'、'.join(best['authors'][:3])}")
    return {**out, "existence": "找得到", "bibliographic": "不符" if diffs else "相符", "differences": diffs, "doi": best["doi"],
            "reason": "標題相符" + ("，但書目資訊有差異" if diffs else "，作者與年份也相符")}


def lookup(q, transport):
    data = transport.get("/works", query_params(q))
    return ((data or {}).get("message") or {}).get("items") or []
