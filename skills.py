"""Soul 與 Skills：Agent 的核心原則與各項能力，都寫成可以直接打開的檔案。

- soul.md：所有 Agent 共同遵守的目標與核心原則，每次呼叫模型都會先讀。
- skills/<名稱>/SKILL.md：每項能力一份。開頭是名稱與「什麼時候用」，平常只讀這兩行，
  要執行那項工作時，才載入完整內容（漸進式揭露）。
"""
from pathlib import Path

ROOT = Path(__file__).parent
SOUL = ROOT / "soul.md"
SKILLS = ROOT / "skills"


def soul():
    return SOUL.read_text(encoding="utf-8") if SOUL.exists() else ""


def _parse(path):
    text = path.read_text(encoding="utf-8")
    meta, body = {}, text
    if text.startswith("---"):
        head, body = text[3:].split("---", 1)
        for line in head.strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
    return meta, body.strip()


ORDER = ["discussion-extract", "topic-suggest", "goal-setting", "goal-check", "task-planning", "code-template", "result-review", "result-revise", "writing-style"]  # 依工作流程排列


def list_skills():
    """只讀每個 Skill 的名稱與用途（第一層），不載入完整內容。"""
    out = []
    for f in sorted(SKILLS.glob("*/SKILL.md")):
        meta, _ = _parse(f)
        out.append({"slug": f.parent.name, "name": meta.get("name", f.parent.name),
                    "description": meta.get("description", ""), "path": f})
    return sorted(out, key=lambda x: ORDER.index(x["slug"]) if x["slug"] in ORDER else 99)


def load(slug):
    """執行某項工作時才載入完整的 Skill（第二層）。D5：有啟用中的版本（經過隔離測試與組長核准）時用那一版。"""
    try:
        from core import skill_registry
        got = skill_registry.active_content(slug)
    except Exception:  # noqa: BLE001  沒有資料庫或舊版結構時用內建檔案
        got = None
    if got:
        return got
    path = SKILLS / slug / "SKILL.md"
    if not path.exists():
        raise FileNotFoundError(f"找不到 Skill：{slug}")
    meta, body = _parse(path)
    return meta.get("name", slug), body


def system_for(slug, project_id=None, form=None):
    """組合這次呼叫的系統指示：先放 Soul，再放這次用到的 Skill。回傳 (指示文字, Skill 名稱)。
    D5：有專題或作業形式時，依 Skill 的適用範圍選用（例如某門課專用的版本），沒有符合的就用一般版本。"""
    got = None
    if project_id is not None or form:
        try:
            from core import skill_registry
            got = skill_registry.select(slug, project_id=project_id, form=form)
        except Exception:  # noqa: BLE001  舊版資料庫沒有 Skills 表時用一般版本
            got = None
    try:
        name, body = got or load(slug)
    except FileNotFoundError:
        return soul(), None
    return f"{soul()}\n\n# 這次使用的 Skill：{name}\n\n{body}", name
