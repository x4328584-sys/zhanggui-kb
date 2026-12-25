"""P30 只用合成目录和伪造的分数，不需要数据库或真实模型。"""
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parent))

from app.query_process.dialogue.catalog_mentions import resolve_catalog,setting_choice
from app.query_process.agent.nodes.node_query_plan import node_query_plan
from app.query_process.agent.nodes.node_rerank import dynamic_top_k
from app.query_process.citation_check import check_markers
from app.query_process.tuning import PROFILES,use_query_profile
from app.query_process.query_planning import needs_query_plan
from check_p28_answer import prompt,doc

A,B="HUAWEI MateBook B3-420","华为擎云 G540"
P,Q="Pantum P3030D","Pantum P3500"
C="LJ2268/LJ2268W"
D="Aolynk CB304n Cable 网桥"
E="Norel ZX9100"
NAMES=[A,B,P,Q,C,D,E,"华为平板 C3","华为擎云 L420x","华为擎云 L420","M7208W Pro"]


class Scope(unittest.IsolatedAsyncioTestCase):
    def test_catalog_derived(self):
        for q,n in [("办公室想知道，ZX9100 如何开机？",E),("CB304n 连接方式有哪些？",D),
                    ("华为擎云 L420x 如何开机？","华为擎云 L420x")]:
            self.assertEqual(resolve_catalog(q,[],NAMES),("manual",[n]))
        self.assertEqual(resolve_catalog("ZX9100 怎么安装？",[],NAMES+["Beta ZX9100"])[0],"ask")
        self.assertIsNone(resolve_catalog("ZX9100 怎么安装？",[],[A,B]))
        self.assertIsNone(resolve_catalog("C3 如何开机？",[],NAMES))

    def test_noninitial(self):
        for q in ["想确认一下，P3030D 的重量和 P3500 的重量各是多少？",
                  "请问一下奔图 P3030D 与 P3500 相比哪个更轻？"]:
            self.assertEqual(resolve_catalog(q,[P],NAMES),("manual_pair",[P,Q]))

    def test_attributes(self):
        for tail in ["分别有几个 USB 3.2 Gen1 接口？","F10 分别是什么功能？不是开机时的动作。",
                     "分别支持华为分享吗？","分别能连接联想电脑吗？","分别兼容 H3C 网关吗？"]:
            self.assertEqual(resolve_catalog(A+" 和 "+B+" "+tail,[A,B],NAMES),("manual_pair",[A,B]))

    def test_protect(self):
        for q in ["P3500 Pro 怎么用？","Aolynk P3500 怎么用？","戴尔 P3500 怎么用？",
                  "P3500 和 P3030D 还有 X888 分别如何开机？","不要 P3500 和 P3030D 对比",
                  "P3500 已退货，怎么用？","P3500 与 P3030D 分别怎么安装，另有一台 ZX9100？",
                  "P3500 和 P3500 一样吗？","M7208W 怎么安装？","ZX9100A 怎么开机？"]:
            with self.subTest(q=q):
                self.assertFalse((resolve_catalog(q,[],NAMES) or (None,[]))[1])

    def test_settings(self):
        self.assertTrue(setting_choice("路由器工作模式选哪一项？"))
        for q in ["选哪款笔记本？","帮我推荐路由器","我要选购路由器，选哪个模式？"]:
            self.assertFalse(setting_choice(q))

    async def test_series(self):
        q="LJ2268 和 LJ2268W 在双面打印上有什么区别？"
        self.assertEqual(resolve_catalog(q,[],NAMES),("manual",[C]))
        state=dict(original_query=q,item_names=[C])
        with use_query_profile("p30-scope"):
            self.assertTrue(needs_query_plan(state))
            result=await node_query_plan(state)
            plan=result["query_plan"]
            self.assertEqual(plan["mode"],"parallel")
            self.assertEqual([s["item_names"] for s in plan["subqueries"]],[[C],[C]])
            self.assertEqual([s["query"].split()[0] for s in plan["subqueries"]],["LJ2268","LJ2268W"])
            with patch.dict("os.environ",{"QUERY_PLAN_ENABLED":"0"}):
                self.assertEqual((await node_query_plan(state))["query_plan"]["mode"],"single")


class Evidence(unittest.TestCase):
    def test_reference_tables(self):
        with self.assertNoLogs("zhanggui",level="WARNING"):
            self.assertEqual(check_markers("依据[1][2][M3]",[],[{},{}],direct=True,streamed=True),0)
        with self.assertLogs("zhanggui",level="WARNING") as captured:
            count=check_markers("私有内容[1][2][8][0][M12]",[dict(text="原文[8]")],[],direct=False,streamed=True)
        self.assertEqual(count,3)
        self.assertIn("原文同号=1",str(captured.output))
        self.assertNotIn("私有内容",str(captured.output))

    def test_score_floor_and_cap(self):
        def select(p,scores,web=False):
            return len(dynamic_top_k([dict(doc={},score=x) for x in scores],policy=PROFILES[p],web=web))
        scores=[.96,.82,.60,.56,.53,.51,.05]
        self.assertEqual(select("p27-manual",scores),1)
        self.assertEqual(select("p30-score50",scores),5)
        self.assertEqual(select("p30-score60",scores),5)
        self.assertEqual(select("p30-score60",[.96,.60,.49]),2)
        self.assertEqual(select("p30-score60",[.05]),0)
        self.assertEqual(select("p30-score60",scores,True),1)
        with self.assertRaises(ValueError):
            replace(PROFILES["p27-manual"],protect_score=1.2)

    def test_prompt_isolation(self):
        for q in ["功耗多少？","温度范围是否合规？"]:
            self.assertEqual(prompt([doc()],"p29-gap",original_query=q),
                             prompt([doc()],"p30-gap",original_query=q))
        a=prompt([doc()],"p29-gap",original_query="甲：功率？乙：电压？")
        b=prompt([doc()],"p30-gap",original_query="甲：功率？乙：电压？")
        self.assertNotEqual(a[0],b[0])
        self.assertEqual(a[1],b[1])
        self.assertEqual(replace(PROFILES["p26-subject"],catalog_mentions=True),PROFILES["p30-scope"])
        self.assertEqual(replace(PROFILES["p29-gap"],partial_gap=True),PROFILES["p30-gap"])


if __name__=="__main__":
    unittest.main()
