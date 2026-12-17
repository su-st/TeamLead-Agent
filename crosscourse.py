"""跨課程時程：把所有專題的截止日、組長審核期間與其他行程放在一起，找出撞期並提出調整建議。

建議只是建議，組長按「套用」才會更新，而且只會把組員截止日往前移，不會動老師的截止日。
"""
import json
from datetime import date, timedelta

import db
import planning as pl

NEAR_DAYS = 3  # 兩個重要日期相差幾天以內算撞期


def windows(today):
    """每個進行中的小組專題：組員截止日到老師截止日之間，是組長審核與整合的期間。"""
    out = []
    for p in db.list_projects():
        for stage in ("期中", "期末"):
            st_row = db.get_stage(p["id"], stage)
            if not st_row or not st_row["deadline"] or st_row["completed_at"]:
                continue  # 已完成繳交的階段不用再安排
            dl = date.fromisoformat(st_row["deadline"])
            if dl < today:
                continue
            buf = (st_row["buffer_days"] if st_row["buffer_days"] is not None else 7) if p["kind"] == "小組" else 0
            early = (st_row["early_days"] or 0) if p["kind"] == "小組" else 0
            out.append({"pid": p["id"], "stage": stage, "name": f"{p['course']}{stage}", "deadline": dl,
                        "member_due": dl - timedelta(days=buf), "buffer": buf, "review": max(buf - early, 0),
                        "group": p["kind"] == "小組",
                        "has_tasks": bool(db.list_tasks(p["id"], stage))})
    return out


def timeline(today, horizon=60):
    """未來的重要日期，給首頁列表用。"""
    rows = []
    for w in windows(today):
        if (w["deadline"] - today).days <= horizon:
            rows.append({"日期": w["deadline"], "事項": f"{w['name']} 截止", "類型": "專題截止"})
            if w["group"] and w["has_tasks"] and w["member_due"] >= today:
                rows.append({"日期": w["member_due"], "事項": f"{w['name']} 組員交件", "類型": "組員截止"})
    for e in db.list_events():
        d = date.fromisoformat(e["date"])
        if today <= d and (d - today).days <= horizon:
            rows.append({"日期": d, "事項": e["name"], "類型": "其他行程"})
    return sorted(rows, key=lambda r: r["日期"])


def clashes(today):
    """回傳 [{text, pid, stage, add_days 或 None}]。"""
    ws = windows(today)
    out = []
    events = [(date.fromisoformat(e["date"]), e["name"]) for e in db.list_events()]

    def busy(d1, d2):
        return [n for d, n in events if d1 <= d <= d2]

    group = [w for w in ws if w["group"] and w["has_tasks"]]
    # 1. 單一專題：組長審核期間有其他行程，審核時間變少
    for w in group:
        ev = busy(w["member_due"], w["deadline"])
        short = w["review"] + len(ev) - w["buffer"]
        if ev and short > 0:
            ok = w["member_due"] - timedelta(days=short) >= today + timedelta(days=2)
            out.append({"pid": w["pid"], "stage": w["stage"], "add_days": short if ok else None,
                        "text": f"{w['name']}的組長審核期間有「{'、'.join(ev)}」，審核時間會少 {len(ev)} 天。"
                                + (f"建議把組員截止日提前 {short} 天。" if ok else "時間已經不夠調整，請預留好時間。")})
    # 2. 兩門課的組長審核期間重疊：先審完截止較早的，再審另一門，時間夠不夠
    for i, a in enumerate(group):
        for b in group[i + 1:]:
            first, second = (a, b) if a["deadline"] <= b["deadline"] else (b, a)
            if second["member_due"] > first["deadline"]:
                continue  # 沒有重疊
            start = min(first["member_due"], second["member_due"])
            span = (second["deadline"] - start).days
            ev = busy(start, second["deadline"])
            need = first["review"] + second["review"] + len(ev)
            short = need - span
            if short <= 0:
                continue
            ok = first["member_due"] - timedelta(days=short) >= today + timedelta(days=2)
            out.append({
                "pid": first["pid"], "stage": first["stage"], "add_days": short if ok else None,
                "text": (f"{first['name']}和{second['name']}的組長審核期間重疊。依序審核兩份成果需要 {need} 天"
                         + (f"（含{'、'.join(ev)}）" if ev else "") +
                         f"，但從 {pl.fmt_date(start)} 到 {pl.fmt_date(second['deadline'])} 只有 {span} 天。"
                         + (f"建議把{first['name']}的組員截止日提前 {short} 天，先審完{first['name']}，再審{second['name']}。" if ok else
                            "時間已經不夠把組員截止日往前移，建議先和組員溝通，請他們盡量提早交。"))})
    # 3. 兩個截止日或行程相差 3 天以內（個人專題也算）
    dates = [(w["deadline"], f"{w['name']}截止") for w in ws] + [(date.fromisoformat(e["date"]), e["name"]) for e in db.list_events()]
    dates = sorted(x for x in dates if x[0] >= today)
    for i, (d1, n1) in enumerate(dates):
        for d2, n2 in dates[i + 1:]:
            if 0 <= (d2 - d1).days <= NEAR_DAYS and not any(n1[:-2] in c["text"] and n2[:-2] in c["text"] for c in out):
                out.append({"pid": None, "stage": None, "add_days": None,
                            "text": f"{n1}（{pl.fmt_date(d1)}）和{n2}（{pl.fmt_date(d2)}）相差 {(d2 - d1).days} 天，那幾天會比較忙，可以提早準備。"})
    return out


def apply_clash(c, today=None):
    apply_shift(c["pid"], c["stage"], c["add_days"], today)


def apply_shift(pid, stage, add_days, today=None):
    """把組員截止日往前移 add_days 天：預留天數增加，未到期的任務截止日依比例往前壓縮。"""
    today = today or date.today()
    st_row = db.get_stage(pid, stage)
    old_buf = st_row["buffer_days"] if st_row["buffer_days"] is not None else 7
    deadline = date.fromisoformat(st_row["deadline"])
    old_due, new_due = deadline - timedelta(days=old_buf), deadline - timedelta(days=old_buf + add_days)
    span_old, span_new = max((old_due - today).days, 1), max((new_due - today).days, 1)

    def shift(d):
        d = date.fromisoformat(d) if isinstance(d, str) else d
        if d <= today:
            return d
        return today + timedelta(days=max(1, round((d - today).days * span_new / span_old)))

    for t in db.list_tasks(pid, stage):
        if t["due_date"]:
            db.update_task(t["id"], due_date=shift(t["due_date"]).isoformat())
    phases = pl.load_list(st_row, "phases")
    for ph in phases:
        if ph.get("due"):
            ph["due"] = shift(ph["due"]).isoformat()
    db.update_stage(pid, stage, buffer_days=old_buf + add_days, early_days=(st_row["early_days"] or 0) + add_days,
                    phases=json.dumps(phases, ensure_ascii=False))
    db.log(pid, "組長", "採用跨課程調整建議", stage=stage,
           result=f"組員截止日提前 {add_days} 天（預留天數 {old_buf} → {old_buf + add_days}）")


def rescale_dues(pid, stage, old_deadline, today=None):
    """截止日改了之後，把未到期的任務截止日依比例調整，讓組員截止日一樣是「老師截止日減預留天數」。"""
    today = today or date.today()
    st_row = db.get_stage(pid, stage)
    buf = st_row["buffer_days"] if st_row["buffer_days"] is not None else 7
    old_md = date.fromisoformat(old_deadline) - timedelta(days=buf)
    new_md = date.fromisoformat(st_row["deadline"]) - timedelta(days=buf)
    span_old, span_new = max((old_md - today).days, 1), max((new_md - today).days, 1)

    def shift(d):
        d = date.fromisoformat(d) if isinstance(d, str) else d
        if d <= today:
            return d
        return today + timedelta(days=max(1, round((d - today).days * span_new / span_old)))

    for t in db.list_tasks(pid, stage):
        if t["due_date"]:
            db.update_task(t["id"], due_date=shift(t["due_date"]).isoformat())
    phases = pl.load_list(st_row, "phases")
    for ph in phases:
        if ph.get("due"):
            ph["due"] = shift(ph["due"]).isoformat()
    db.update_stage(pid, stage, phases=json.dumps(phases, ensure_ascii=False))
    db.log(pid, "組長", "依新的截止日調整任務截止日", stage=stage,
           result=f"組員截止日 {old_md.isoformat()} → {new_md.isoformat()}")
