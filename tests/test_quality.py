import unittest
from tests import _env
from core import review_evidence as ev, writing,polish
from core.tx import RuleViolation
from unittest.mock import patch

class Scope(unittest.TestCase):
    def test_limits(self):
        for msg,expected in [
            ("請潤飾 T2 報告的研究結論，保留原始數據和研究限制。","研究結論"),
            ("請改寫研究方法並保留研究結果與研究限制","研究方法"),
            ("不要變動研究結論，請潤飾摘要","摘要"),
            ("潤飾整篇，保留研究限制與研究背景",""),
            ("依據研究結果，潤飾研究限制","研究限制"),
            ("請潤飾第 9 節，請不要改寫研究結果","第9節")]:
            with self.subTest(msg=msg):self.assertEqual(writing.section_name(msg),expected)
        with self.assertRaises(RuleViolation):writing.section_name("潤飾摘要與結論")
    def test_indirect(self):
        c="系統準確率"
        for line,title in [("已有文獻，系統準確率為92%。","結果"),("系統準確率為92%。","文獻回顧"),
                           ("系統準確率為92%。","研究背景"),("其他研究發現系統準確率為92%。","結果")]:
            it=dict(結果="達到",依據="系統準確率為92%。",說明="符合。")
            ev.guard_quote(c,it,[dict(title=title,text=line)])
            self.assertEqual(it["結果"],"無法判斷")
            self.assertFalse(it["依據"])
    def test_criteria(self):
        good="本組系統實驗結果顯示，ModelX-2 分類準確率為92%。"
        wrong="本組系統實驗結果顯示，ModelZ-3 分類準確率為98%。"
        irrelevant="本組系統實驗結果顯示，ModelX-2 的召回率為92%。"
        c="報告與簡報的系統 ModelX-2 準確率"
        rows=[dict(title="結果",text=x,seq=i,id=i) for i,x in enumerate([wrong,irrelevant,good],1)]
        sent,_,bank=ev.bundle(rows,wrong+"\n"+irrelevant,[{"content":c}])
        it=dict(結果="達到",依據="S1",報告依據=good,說明="均符合。")
        ev.check(c,it,bank,True)
        self.assertEqual(it["結果"],"無法判斷")
        self.assertFalse(it["依據"])
        self.assertNotIn(wrong,it["說明"])
        self.assertNotIn(irrelevant,it["說明"])
        self.assertIn(good,it["說明"])
        it=dict(結果="達到",依據=good,說明="符合。")
        ev.guard_quote("系統 ModelX-2 準確率",it,rows)
        self.assertEqual(it["結果"],"達到")
        it.update(修改建議="請引用其他研究的數據 99%。")
        ev.guard_quote("系統 ModelX-2 準確率",it,rows)
        self.assertEqual(it["結果"],"無法判斷")
        self.assertFalse(it["修改建議"])
    def test_punctuation(self):
        x="樣本不足，仍需驗證。"
        self.assertTrue(writing.fidelity({"方式":"取代","原文":x,"修改後":x.replace("，","。")},x,x,""))
