"""模型設定、授權、組員同意的後端服務（取代 tools/model_policy.py 的手動操作，CLI 仍保留）。

不回傳、不儲存任何金鑰或密碼。金鑰只放在 .env，這裡只回報「有沒有設定」。
"""
import os

import db
from core import gate, permissions
from core.tx import RuleViolation


def model_policy():
    st = gate.status()
    prof = st["profile"]
    return {"mock": st["mock"], "profile": prof, "model_external": st["model_external"], "cost_model": st["cost_model"],
            "disclosure": {"id": st["disclosure"][0], "text": st["disclosure"][1]} if st["disclosure"] else None,
            "key_configured": bool(os.getenv("GEMINI_API_KEY")),  # 只回報有沒有設定，不回傳內容
            "tiers": list(gate.TIERS)}


def declare(tier, by="組長", note=""):
    if os.getenv("TEAMLEAD_UAT") and (tier!="免費" or os.getenv("TEAMLEAD_UAT")!="Gemini"):
        from core.tx import RuleViolation
        raise RuleViolation("本機請在模型服務選取型號，Gemini 限免費方案。")
    gate.declare_profile(tier, by=by, note=note or "")
    return model_policy()


def consents(project_id):
    """這個專題每位成員目前對「傳送外部模型」的同意狀態（是否針對目前方案）。"""
    if not db.get_project(project_id):
        return None
    tier = (gate.profile() or {}).get("tier")
    out = []
    for m in db.list_members(project_id):
        last = db.query("SELECT method FROM member_consents WHERE member_id=? AND scope='傳送外部模型' ORDER BY id DESC LIMIT 1", (m["id"],))
        st = gate.consent_state(m["id"])
        out.append({"member_id": m["id"], "name": m["name"], "role": m["role"],
                    "decision": None if st["state"] == "未表示" else st["state"], "state": st["state"],
                    "allowed_decisions": gate.allowed_consent_decisions(st["state"]),
                    "method": last[0]["method"] if last else None,
                    "recorded_at": st["recorded_at"], "valid_for_current_tier": gate.consent_ok(m["id"], tier)})
    return {"tier": tier, "members": out}


def record_consent(member_id, decision, method, by="組長"):
    if not db.query("SELECT 1 FROM members WHERE id=?", (member_id,)):
        raise RuleViolation("找不到這位成員。")
    r = gate.record_external_consent(member_id, decision, method, by=by)
    return {"member_id": member_id, **r, "allowed_decisions": gate.allowed_consent_decisions(r["state"]),
            "valid_for_current_tier": gate.consent_ok(member_id)}


def list_permissions():
    rows = db.query("SELECT id, scope, resource, granted_by, granted_at, expires_at, revoked_at, note FROM permissions ORDER BY id DESC")
    return {"scopes": [{"scope": k, "label": v, "exact_only": k in permissions.EXACT_ONLY} for k, v in permissions.SCOPES.items()],
            "grants": [dict(r, active=r["revoked_at"] is None and (r["expires_at"] is None or r["expires_at"] > db.now())) for r in rows]}


def grant(scope, resource="*", by="組長", note=None, expires_at=None):
    permissions.grant(scope, by=by, resource=resource or "*", note=note, expires_at=expires_at)
    return list_permissions()


def revoke(scope, resource="*", by="組長"):
    if scope not in permissions.SCOPES:
        raise RuleViolation(f"沒有這個授權範圍：{scope}")
    permissions.revoke(scope, by=by, resource=resource or "*")
    return list_permissions()
