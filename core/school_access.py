"""UAT only. Keep credentials separate from consent, projects and prompts."""
import time
from core import course_catalog as catalog, local_vault, station
from core.tx import RuleViolation

NAME="Moodle"
_failed=False


def status():
    with catalog._lock:
        s=catalog._session
        left=max(0,int(s["guard"].expires-time.monotonic())) if s else 0
        return dict(active=bool(s and left),seconds=left,saved=local_vault.access(NAME),failed=_failed)


def control(action,**values):
    global _failed
    from core import formal, integrations, permissions
    if not formal.enabled():
        station.require("Ollama")
    with catalog._lock:
        if action=="forget":
            catalog.close()
            local_vault.access(NAME,"forget")
            _failed=False
            if formal.enabled():
                permissions.revoke("real:Moodle")
                permissions.revoke("read:Moodle:intake_files")
                integrations.revoke(NAME)
            return {"removed":True}
        if action=="disconnect":
            catalog.close()
            return {"closed":True}
        if formal.enabled() and action=="login" and values.get("policy") is True:
            from core.station_tools import SCOPES
            if not permissions.allowed("real:Moodle") or integrations.mode(NAME)!="已授權":
                integrations.declare_credential(NAME,True)
                r=integrations.get(NAME)
                with __import__("core.tx",fromlist=["transaction"]).transaction() as c:
                    import json,db
                    c.execute("UPDATE integrations SET mode='已授權', scopes=?, authorized_by='組長', authorized_at=?, revoked_at=NULL, rev=rev+1 WHERE platform=?",(json.dumps([SCOPES[NAME]],ensure_ascii=False),db.now(),NAME))
                    integrations._event(c,NAME,"授權",{"scope":"本人唯讀登入"},simulated=False)
                permissions.grant("real:Moodle",note="本人在登入表單確認唯讀範圍")
        if action=="resume" and values.get("active_only") and not catalog._session:
            raise RuleViolation("目前未登入 Moodle，可直接使用本機附件。")
        boundary=list(catalog._access())
        if action=="resume" and catalog._session:
            return dict(catalog.discover(owner=catalog._session["owner"] if formal.enabled() else values.get("owner")),owner=catalog._session["owner"])
        if catalog._session:
            raise RuleViolation("請先結束原有連線再重新登入。")
        manual=action=="login"
        if manual:
            credentials=(values.pop("username"),values.pop("password"))
        else:
            record=local_vault.access(NAME,"read")
            if record["binding"]!=boundary:
                raise RuleViolation("授權範圍已變動，請重新輸入帳密。")
            if action=="resume" and (_failed or (not record.get("auto",False) if formal.enabled() else record["until"]<=time.time())):
                raise RuleViolation("未啟用自動登入、已失效或期限已到，請由本人重新連接。")
            credentials=record["login"]
        try:
            catalog._start(credentials)
            s=catalog._session
            s["guard"].check()
            if list(s["guard"].bound)!=boundary:
                raise RuleViolation("授權已變更。")
            if manual and values["save"]:
                local_vault.access(NAME,"save",dict(login=credentials,binding=boundary,
                    until=time.time()+604800 if values["auto"] else 0,
                    **({"auto":values["auto"]} if formal.enabled() else {})))
            elif manual and not formal.enabled() and local_vault.access(NAME):
                local_vault.access(NAME,"forget")
            _failed=False
            if formal.enabled():
                from core import connectors
                connectors.record(NAME,"連線檢查",{"ok":True,"courses":len(s["courses"])},False)
            return dict(owner=s["owner"],courses=s["courses"],source="Moodle 本人儀表板")
        except Exception as exc:
            catalog.close()
            _failed=True
            if not formal.enabled() and (not manual or local_vault.access(NAME)):
                local_vault.access(NAME,"forget")
            if isinstance(exc,RuleViolation):
                raise
            raise RuleViolation("未取得有效登入及課程清單。請核對登入方式、網路或校方驗證。已停止自動登入。") from None
