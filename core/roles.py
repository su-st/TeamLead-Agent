"""v1.1 §05. Responsibility is independent of provider, model and activity."""
MAIN, MAKE, REVIEW, LEARN, PLAN = ("主控Agent","製作Agent","審核Agent","學習Agent","資源規劃Agent")
ROLES = {
    MAIN: dict(desc="意圖、計畫、委派與整合", kinds=("題目建議","產生目標","規劃分工","對話回覆","題目檢查","討論擷取"),
               purposes=("建案文字分析","題目方向建議","題目檢查","整理討論資料","產生目標","規劃分工","對話","對話摘要"),
               actions=("topic.confirm","goals.confirm","tasks.confirm","requirements.review","draft.edit","discussion.pick","specialist.control")),
    MAKE: dict(desc="文件、程式、研究與執行", kinds=("風格潤飾","匯出","程式範本"),
               purposes=("程式範本","製作修改副本","風格潤飾"),actions=()),
    REVIEW: dict(desc="獨立審查、證據與核驗", kinds=("成果送審","版本交叉審查","目標證據審查"),
                 purposes=("成果審核","成果審核（舊版流程）","檢查目標","版本獨立審查"),actions=("review.confirm","pair.opinion")),
    LEARN: dict(desc="記憶、策略、經驗與能力管理", kinds=("範例歸納","回饋歸納","修訂歸納"),
                purposes=("歸納寫作規則","檢查規則衝突"),actions=("rule.adopt","skill.activate","learning.rule")),
    PLAN: dict(desc="跨專題排程、時間、額度、成本、運算資源與風險", kinds=("資源風險分析",),
               purposes=("資源風險分析",),actions=("crosscourse.shift","model.budget")),
}
JOBS = {kind:role for role,s in ROLES.items() for kind in s["kinds"]}
PURPOSES = {p:role for role,s in ROLES.items() for p in s["purposes"]}
ACTIONS = {a:role for role,s in ROLES.items() for a in s["actions"]}
