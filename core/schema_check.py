"""資料庫結構描述與比對（inspect_db 與遷移共用）。

比對的項目：欄位（型別、NOT NULL、預設值、主鍵）、外鍵與刪除規則、索引（唯一、欄位、部分索引的 WHERE 條件）、
CHECK 約束、觸發器（名稱與內容）。欄位順序不比（舊資料庫用 ALTER 補欄位，順序本來就可能不同）。
"""
import re

_WS = re.compile(r"\s+")


def norm(sql):
    s = _WS.sub(" ", (sql or "").strip())
    s = re.sub(r"(?i)\bIF NOT EXISTS\b ?", "", s)
    s = re.sub(r"\s*([(),=<>])\s*", r"\1", s)
    return s.rstrip(";").strip()


def checks(table_sql):
    """表定義裡的 CHECK 約束（括號平衡地取出），回傳排序後的清單。"""
    out, s, i = [], table_sql or "", 0
    for m in re.finditer(r"(?i)\bCHECK\s*\(", s):
        start = m.end() - 1
        depth = 0
        for j in range(start, len(s)):
            if s[j] == "(":
                depth += 1
            elif s[j] == ")":
                depth -= 1
                if depth == 0:
                    out.append(norm(s[start + 1:j]))
                    break
    return sorted(out)


def describe(conn):
    out = {}
    tables = conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    for t, tsql in tables:
        cols = {r[1]: ((r[2] or "").upper(), bool(r[3]), None if r[4] is None else str(r[4]), r[5])
                for r in conn.execute(f'PRAGMA table_info("{t}")')}
        fks = sorted((r[3], r[2], r[4], r[5], r[6]) for r in conn.execute(f'PRAGMA foreign_key_list("{t}")'))
        idx = []
        for r in conn.execute(f'PRAGMA index_list("{t}")'):
            icols = tuple(c[2] for c in conn.execute(f'PRAGMA index_info("{r[1]}")'))
            where = ""
            if r[4]:  # 部分索引
                isql = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (r[1],)).fetchone()
                m = re.search(r"(?is)\bWHERE\b(.*)$", isql[0] if isql and isql[0] else "")
                where = norm(m.group(1)) if m else "?"
            idx.append((bool(r[2]), icols, where))
        trg = {name: norm(sql) for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (t,))}
        out[t] = {"columns": cols, "fks": fks, "indexes": sorted(idx), "checks": checks(tsql), "triggers": trg}
    return out


def compare(exp, real):
    """回傳差異清單（空的代表結構完全符合）。"""
    d = []
    for t in sorted(set(exp) - set(real)):
        d.append(f"缺少資料表：{t}")
    for t in sorted(set(real) - set(exp)):
        d.append(f"程式碼沒有定義的資料表：{t}")
    for t in sorted(set(exp) & set(real)):
        e, r = exp[t], real[t]
        for c in sorted(set(e["columns"]) - set(r["columns"])):
            d.append(f"{t} 缺少欄位：{c}")
        for c in sorted(set(r["columns"]) - set(e["columns"])):
            d.append(f"{t} 多出欄位：{c}")
        for c in sorted(set(e["columns"]) & set(r["columns"])):
            et, enn, ed, epk = e["columns"][c]
            rt, rnn, rd, rpk = r["columns"][c]
            if et != rt:
                d.append(f"{t}.{c} 型別不同：預期 {et or '未指定'}，實際 {rt or '未指定'}")
            if enn != rnn:
                d.append(f"{t}.{c} NOT NULL 不同：預期 {'是' if enn else '否'}，實際 {'是' if rnn else '否'}")
            if ed != rd:
                d.append(f"{t}.{c} 預設值不同：預期 {ed}，實際 {rd}")
            if epk != rpk:
                d.append(f"{t}.{c} 主鍵設定不同")
        if e["fks"] != r["fks"]:
            d.append(f"{t} 外鍵不同：預期 {e['fks']}，實際 {r['fks']}")
        for i in sorted(set(e["indexes"]) - set(r["indexes"])):
            d.append(f"{t} 缺少{'唯一' if i[0] else ''}索引：{', '.join(i[1])}" + (f"（條件 {i[2]}）" if i[2] else ""))
        for i in sorted(set(r["indexes"]) - set(e["indexes"])):
            d.append(f"{t} 多出{'唯一' if i[0] else ''}索引：{', '.join(i[1])}" + (f"（條件 {i[2]}）" if i[2] else ""))
        for c in sorted(set(e["checks"]) - set(r["checks"])):
            d.append(f"{t} 缺少 CHECK 約束：{c[:80]}")
        for c in sorted(set(r["checks"]) - set(e["checks"])):
            d.append(f"{t} 多出 CHECK 約束：{c[:80]}")
        for n in sorted(set(e["triggers"]) - set(r["triggers"])):
            d.append(f"{t} 缺少觸發器（資料規則）：{n}")
        for n in sorted(set(r["triggers"]) - set(e["triggers"])):
            d.append(f"{t} 多出觸發器：{n}")
        for n in sorted(set(e["triggers"]) & set(r["triggers"])):
            if e["triggers"][n] != r["triggers"][n]:
                d.append(f"{t} 觸發器內容不同：{n}")
    return d
