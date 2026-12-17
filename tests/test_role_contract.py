"""Black-box role expectations derived from §05 and §09-2, independent of role registry."""
import unittest
from tests import _env
import db
from core import jobs, monitor, gate, worker, model_budget, confirmations

EXPECTED=["主控Agent","製作Agent","審核Agent","學習Agent","資源規劃Agent"]


class Roles(unittest.TestCase):
    def setUp(self):
        _env.fresh_db()
        self.pid=_env.sample_project(db)
        worker._load_handlers()

    def role(self,index):
        rows=monitor.agents_status()["roles"]
        self.assertEqual([r["role"] for r in rows],EXPECTED)
        return rows[index]

    def test_routing_and_history(self):
        from agents import main_agent,style_agent
        db.log(self.pid,"主控Agent","產生程式範本")
        main_agent.code_template(self.pid,"期末",dict(code="T1",name="合成",task_type="程式",
                                  description="資料合併",criteria="測試",deliverable="報告"))
        style_agent.learn_from_examples(self.pid,[("合成","測試用合成文字。")])
        self.assertEqual([r["actor"] for r in db.query("SELECT actor FROM logs WHERE action='產生程式範本' ORDER BY id")],
                         ["主控Agent","製作Agent"])
        self.assertEqual(db.query("SELECT actor FROM logs WHERE action='歸納規則'")[-1]["actor"],"學習Agent")
        self.assertEqual(self.role(1)["calls"][0]["purpose"],"程式範本")
        self.assertEqual(self.role(3)["calls"][0]["purpose"],"歸納寫作規則")
        self.assertEqual(self.role(3)["health"],"未知")
        for purpose,owner in (("題目檢查",0),("整理討論資料",0),("成果審核",2),("檢查規則衝突",3)):
            gate.call_text(purpose,"合成",project_id=self.pid,sources=[],task="code_template")
            self.assertEqual(self.role(owner)["calls"][0]["purpose"],purpose)
            self.assertEqual(self.role(owner)["calls"][0]["mock"],1)

    def test_delegation_and_expiry(self):
        parent,_=jobs.create("對話回覆","來源",project_id=self.pid)
        child,_=jobs.create("成果送審","子工作",project_id=self.pid,parent_job_id=parent,payload={"task_id":3})
        r=self.role(2)
        self.assertFalse(r["running"])
        self.assertEqual(r["queued"][0]["parent_job_id"],parent)
        self.assertEqual(r["activity"],"排隊")
        self.assertIsNone(worker.claim("isolated",job_id=child))
        self.assertIsNotNone(worker.claim("controller",job_id=parent))
        self.assertIsNone(worker.claim("isolated",job_id=child))
        jobs.set_status(parent,"完成")
        self.assertIsNotNone(worker.claim("isolated",job_id=child))
        r=self.role(2)
        self.assertEqual(r["running"][0]["task_id"],3)
        self.assertEqual(r["health"],"工作心跳有效")
        db.execute("UPDATE jobs SET heartbeat_at='2000-01-01 00:00:00' WHERE id=?",(child,))
        self.assertEqual(self.role(2)["health"],"資料過期")
        self.assertFalse(self.role(2)["running"])
        db.execute("UPDATE jobs SET lease_until='2000-01-01 00:00:00' WHERE id=?",(child,))
        worker.reconcile()
        self.assertEqual(self.role(2)["activity"],"等待復原")
        worker.claim("resumed",job_id=child)
        self.assertEqual(self.role(2)["activity"],"復原中")
        jobs.set_status(child,"完成")
        self.assertEqual(self.role(2)["recovered_24h"],1)
        self.assertEqual(self.role(2)["health"],"未知")

    def test_resource_confirmation_and_tool(self):
        x=model_budget.request(self.pid,rev=0,mode="隔離演練",model="synthetic",calls=1,minutes=5,limit=1,ceiling=1)
        self.assertIn(str(x["confirmation_id"]),self.role(4)["waiting_reason"])
        confirmations.decide(x["confirmation_id"],True)
        model_budget.simulate(self.pid,1,"a"*32,1)
        self.assertFalse(self.role(4)["waiting"])
        self.assertTrue(self.role(4)["tools"][-1]["last_activity"])
        self.assertFalse(self.role(4)["calls"])
        self.assertIsNone(monitor.agents_status()["watchdog"])

    def test_failure_and_retry(self):
        jid,_=jobs.create("題目建議","測試",project_id=self.pid)
        db.execute("UPDATE jobs SET run_after='2099-01-01 00:00:00' WHERE id=?",(jid,))
        self.assertEqual(self.role(0)["activity"],"等待重試")
        worker.claim("retry",job_id=jid)
        jobs.set_status(jid,"失敗",error="synthetic")
        self.assertEqual(self.role(0)["failures_24h"],1)
        self.assertEqual(self.role(0)["health"],"未知")

    def test_inconclusive_verification_is_not_fault(self):
        from core import deliverables
        tid=db.execute("INSERT INTO tasks(project_id,stage,name) VALUES (?,'期末','報告')",(self.pid,))
        did=deliverables.create(self.pid,"期末","報告",[tid])
        version=deliverables.add_version(did,"上傳",data=b"demo",filename="demo.txt")
        db.execute("INSERT INTO verifications(version_id,check_name,result,created_at) VALUES (?,'文獻','無法核驗',?)",
                   (version,db.now()))
        r=self.role(2)
        self.assertEqual(r["failures_24h"],0)
        self.assertEqual(r["health"],"未知")
        self.assertTrue(r["tools"][0]["last_activity"])

    def test_local_advice_and_no_invented_balance(self):
        from core import skill_registry
        skill_registry.sync_builtin()
        first=db.query("SELECT slug FROM skills ORDER BY id LIMIT 1")[0]["slug"]
        skill_registry.propose(first,"合成候選內容，仍要測試與審核")
        report=monitor.advice()
        self.assertTrue(any(x["slug"]==first for x in report["candidates"]))
        self.assertIsNone(report["plans"][0]["provider_remaining"])
        self.assertIsNone(report["plans"][0]["calls_remaining"])
        self.assertFalse(self.role(3)["calls"])
        self.assertFalse(self.role(4)["calls"])
