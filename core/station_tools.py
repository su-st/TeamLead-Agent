"""Narrow, per-operation access from the synthetic workspace. Never a generic proxy."""
from contextlib import contextmanager
import db
import json
import ipaddress
import os
import re
import secrets
import threading
from urllib.parse import quote

from core import connectors, integrations, station
from core.tx import RuleViolation

SITE="https://moodle.example.invalid"
SCOPES={"Moodle":"本人儀表板、選定課程教師與作業、公告首文、所選作業要求與截止及附件名稱（唯讀）",
        "Crossref":"本人指定的一筆公開 DOI 書目（唯讀）"}
HOSTS={"Moodle":"moodle.example.invalid","Crossref":"api.crossref.org"}
_doi_lock=threading.Lock()
_used=set()


def access(platform):
    station.require("Ollama")
    if platform not in SCOPES:
        raise RuleViolation("此測試站未開放這項操作。")
    if integrations.mode(platform)!="已授權":
        raise RuleViolation("請先核准平台唯讀範圍。")
    row=db.query("SELECT scopes FROM integrations WHERE platform=?",(platform,))
    if not row or json.loads(row[0]["scopes"])!=[SCOPES[platform]]:
        raise RuleViolation("原授權範圍不同，請撤回並重新核准測試站限定範圍。")
    if not connectors.authorized(platform):
        raise RuleViolation("請另行核准實際連線。")


def capability(platform):
    result=dict(scope=SCOPES[platform],ready=False)
    try:
        access(platform)
    except RuleViolation as e:
        result["reason"]=str(e)
    else:
        result["ready"]=True
    return result


@contextmanager
def transport(platform):
    access(platform)
    token=station._lane.set(platform)
    station._addresses.valid=set()
    try:
        yield
    finally:
        station._addresses.valid=set()
        station._lane.reset(token)


def allowed_addresses(rows):
    return {r[4][0] for r in rows if ipaddress.ip_address(r[4][0]).is_global}


def handle():
    # Random client handles, not LMS identifiers, remain valid for this login only.
    return secrets.randbelow(2**48)+1


def doi(doi):
    """One public identifier per explicit grant, no title, email or project data."""
    from core import crossref
    access("Crossref")
    if not isinstance(doi,str) or not re.fullmatch(r"10\.[0-9]{4,9}/[a-zA-Z0-9._;()/-]{1,140}",doi) or ".." in doi or "//" in doi:
        raise RuleViolation("只接受一個公開 DOI，請勿輸入網址、文稿或個資。")
    def identity():
        access("Crossref")
        rows=db.query("""SELECT id FROM permissions WHERE scope='real:Crossref'
            AND resource='*' AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?)
            ORDER BY id DESC LIMIT 1""",(db.now(),))
        if not rows:
            raise RuleViolation("實際連線授權已失效。")
        return rows[0]["id"]
    with _doi_lock:
        grant=identity()
        if grant in _used or db.get_meta("uat:doi:"+str(grant)):
            raise RuleViolation("此授權已使用。如需再查，請先撤回再重新核准連線。")
        _used.add(grant)
        db.set_meta("uat:doi:"+str(grant),db.now())
    try:
        with transport("Crossref"):
            if identity()!=grant:
                raise RuleViolation("授權已變動。")
            response=connectors.HttpTransport("Crossref").get("/works/"+quote(doi,safe="/"))
            if identity()!=grant:
                raise RuleViolation("授權已變動，放棄結果。")
        item=crossref._item(response["message"])
        if (item.get("doi") or "").casefold()!=doi.casefold():
            raise ValueError()
    except Exception:
        raise RuleViolation("未能核對該 DOI。已保留本次使用紀錄，不會自動重送。") from None
    connectors.record("Crossref","查證",{"ok":True,"scope":"單筆公開 DOI"},False)
    return dict(item=item,existence="登錄資料相符",bibliography="待比對原稿",support="無法判定")
