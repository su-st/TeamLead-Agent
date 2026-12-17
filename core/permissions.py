"""授權：預設全部拒絕。只有組長明確授權、還沒撤回也沒過期的範圍才允許。

常用範圍：
- model:external      把內容送給外部模型（例如 Gemini）。模擬模式不需要
- send:content        指定的文件或成果可以去識別後送外部模型（還要相關組員同意目前方案的資料使用說明）
- cost:model          使用會產生費用的模型服務（額外費用預設為 0）
- notify:line         發送 LINE 通知
- platform:moodle     讀取學習平台
- read:共編文件 / read:GitHub / read:組內討論紀錄 / read:外部AI匯入 / read:學習平台
                      把這些來源整理成工作紀錄
"""
import re

import db
from core.tx import RuleViolation, transaction


class PermissionDenied(RuleViolation):
    pass


SCOPES = {
    "model:external": "把內容送給外部模型",
    "notify:line": "發送 LINE 通知",
    "platform:moodle": "讀取學習平台",
    "read:共編文件": "讀取共編文件整理工作紀錄",
    "read:GitHub": "讀取 GitHub 紀錄整理工作紀錄",
    "read:組內討論紀錄": "讀取組內討論紀錄整理工作紀錄",
    "read:外部AI匯入": "整理匯入的外部 AI 對話",
    "read:學習平台": "讀取學習平台整理工作紀錄",
    "send:content": "把指定的文件或成果去識別後送外部模型（resource 例如 document:3、version:12）",
    "cost:model": "使用會產生費用的模型服務",
    "share:cross_project": "把一個專題的資料用在另一個專題（resource 例如 project:3>project:5，不接受全部授權）",
    "real:Crossref": "實際連線 Crossref 查詢文獻書目（會送出參考文獻的作者、年份、標題）",
    "real:GitHub": "實際連線 GitHub 唯讀讀取專題儲存庫",
    "read:Moodle:intake_files": "新增專題時下載已選課程的老師作業與相關公告附件（唯讀）",
    "real:Moodle": "實際登入學習平台唯讀讀取課程資料",
}

# 這些授權只能針對明確的對象，不接受「全部」
EXACT_ONLY = {"share:cross_project": re.compile(r"^project:\d+>project:\d+$")}


def allowed(scope, resource="*", conn=None):
    wild = "" if scope in EXACT_ONLY else ", '*'"  # 只接受明確對象的授權，資料庫裡的「全部」不算
    sql = (f"SELECT 1 FROM permissions WHERE scope=? AND resource IN (?{wild}) AND revoked_at IS NULL"
           " AND (expires_at IS NULL OR expires_at > ?)")
    args = (scope, resource, db.now())
    if conn is not None:
        return conn.execute(sql, args).fetchone() is not None
    return bool(db.query(sql, args))


def require(scope, resource="*", conn=None):
    if not allowed(scope, resource, conn):
        raise PermissionDenied(f"沒有授權：{SCOPES.get(scope, scope)}。要使用請先由組長授權。")


def grant(scope, by="組長", resource="*", expires_at=None, note=None):
    if scope not in SCOPES:
        raise RuleViolation(f"沒有這個授權範圍：{scope}")
    if scope in EXACT_ONLY and (resource == "*" or not EXACT_ONLY[scope].match(resource or "")):
        raise RuleViolation(f"{SCOPES[scope]}要指定明確的對象，不能一次授權全部。")
    with transaction() as c:
        if allowed(scope, resource, conn=c):
            return
        c.execute("INSERT INTO permissions (scope, resource, granted_by, granted_at, expires_at, note) VALUES (?,?,?,?,?,?)",
                  (scope, resource, by, db.now(), expires_at, note))
        c.execute("INSERT INTO logs (ts, actor, action, result) VALUES (?,?,?,?)", (db.now(), by, "授權", SCOPES[scope]))


def revoke(scope, by="組長", resource="*"):
    with transaction() as c:
        c.execute("UPDATE permissions SET revoked_at=?, revoked_by=? WHERE scope=? AND resource=? AND revoked_at IS NULL",
                  (db.now(), by, scope, resource))
        c.execute("INSERT INTO logs (ts, actor, action, result) VALUES (?,?,?,?)", (db.now(), by, "撤回授權", SCOPES.get(scope, scope)))


def active():
    return db.query("SELECT * FROM permissions WHERE revoked_at IS NULL ORDER BY scope")
