"""只验证当前手册的范围边界。候选过滤与回答得分由真实联调另外验证。"""
from copy import deepcopy
import unittest
from unittest.mock import patch

from app.query_process.dialogue import subjects
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.manual_models import resolve_names
from app.query_process.tuning import use_query_profile, current_query_tuning
from app.query_process.query_planning import is_scoped_comparison, pair_fallback, split_covers_pair

A,B = "Pantum P3030D","Pantum P3500"
C,D = "LJ2268/LJ2268W","M7268/M7268W"
E,F = "HUAWEI MateStation B515","HUAWEI MateStation S 12代酷睿版"
G,H = "HUAWEI MateBook B3-420","HUAWEI MateBook B3-430"
K = "H3C NER214W 路由器"
Z = "Z35打印机"
NAMES = [A,B,C,D,E,F,G,H,K,Z,"华为显示器 B3-241H","华为平板 C3","华为擎云 L420",
         "华为擎云 L420x","H3C MSR-XS 系列路由器","HUAWEI MateBook B3-410&B3-510",
         "Z26 MIC机型打印机","Z26通用机型打印机","M7208W Pro","华为擎云 G540"]


def pick(q,extracted=(),names=NAMES):
    return resolve_names(q,extracted,names,device_categories=subjects.device_categories,
                         catalog_kinds=subjects.catalog_kinds)


class TestManualScope(unittest.IsolatedAsyncioTestCase):
    def test_names(self):
        items = [("请问奔图 P3030D 怎么清卡纸？",A),("p3500打印机怎么装驱动？",B),
                 ("联想 LJ2268W 怎么装纸？",C),("Z35 卡纸怎么办？",Z),
                 ("联想M7268W 如何复印？",D),("M7208W Pro 如何更换硒鼓？","M7208W Pro"),
                 ("ＮＥＲ２１４Ｗ 默认无线模式是什么？",K),
                 ("华三 MSR-XS 路由器怎么恢复出厂？","H3C MSR-XS 系列路由器"),
                 ("华为B3-241H支架怎么安装？","华为显示器 B3-241H"),
                 ("擎云 L420x 如何使用快捷键？","华为擎云 L420x"),
                 ("G540怎么充电？","华为擎云 G540")]
        for q,name in items:
            with self.subTest(q=q):
                self.assertEqual(pick(q),("manual",[name]))

    def test_pairs(self):
        for q,expected in [
                ("奔图P3030D和P3500的A4速度分别是多少？",[A,B]),
                ("P3500 与 P3030D 的 A4 打印速度各是多少？",[B,A]),
                ("联想 LJ2268W 与 M7268W 在A4纸上的速度一样吗？",[C,D]),
                ("MateStation B515和MateStation S 12代酷睿版分别如何强制关机？",[E,F]),
                ("MateBook B3-420跟B3-430有何区别？",[G,H])]:
            self.assertEqual(pick(q),("manual_pair",expected))
            state=dict(original_query=q,rewritten_query=q,item_names=expected)
            with use_query_profile("p26-subject"):
                self.assertTrue(is_scoped_comparison(state))
                self.assertTrue(split_covers_pair(pair_fallback(state),expected))

    def test_reject_wrong_variant(self):
        for q in ["C3 怎么截屏？","Z26怎么换纸？","B3-241HX 怎么连线？",
                  "Z35 Pro怎么处理卡纸？","Z35增强版怎么装？","L420x Pro怎么用？",
                  "LJ2268WX怎么装？","P3030D-B怎么用？","P3030 怎么用？",
                  "联想 P3030D 如何清卡纸？","联想 B3-241H 怎么装？",
                  "P3030D和P3500和M7268W分别如何安装？","P3030D 和 惠普 P3500分别怎么用？",
                  "P3030D和P3500还有第三台Z99分别怎么用？","LJ2268和LJ2268W有什么区别？",
                  "P3500已经退货，原来的打印机怎么用？","P3500和我之前的打印机有什么区别？",
                  "Z35 不是我的，怎么设置？","Z35路由器如何重启？","M7208W 怎么用？"]:
            with self.subTest(q=q):
                self.assertFalse((pick(q) or (None,[]))[1])
        self.assertEqual(pick("P3500怎么用？",names=NAMES+["P3500"]),("ask",[]))
        self.assertFalse(pick("奔图 P3030D 如何装纸？",["P3030D","XX900"]))
        self.assertFalse(pick("P3500如何安装？",names=[A]))
        self.assertEqual(pick("P3500如何安装？"),("manual",[B]))

    async def test_dialogue(self):
        original="奔图 P3030D 与 P3500 的 A4 速度分别是多少？"
        async def understand(*_):
            return dict(intent="product_query",confidence=.94,operation="start",item_names=["奔图 P3030D","P3500"],
                        rewritten_query=original,needs_clarification=True)
        def names(q,extracted,owned):
            reason,labels=pick(q,extracted)
            return reason,[dict(name=n,entity_id=f"n{i}",source="milvus",query_name=n,aliases=[],
                                match_method="exact",score_type="exact_name") for i,n in enumerate(labels)]
        state={}
        with patch.object(subjects,"resolve",side_effect=names),use_query_profile("p26-subject"):
            before=deepcopy(state)
            result=await process_dialogue_turn(original,[],state,"test-01",understand=understand)
            self.assertEqual(state,before)
            self.assertEqual(result["rewritten_query"],original)
            self.assertEqual(result["item_names"],[A,B])
            self.assertEqual(result["intent_status"],"clear")
            self.assertNotIn("verified_owned_name",result)
        with use_query_profile("p26-original"):
            self.assertFalse(current_query_tuning().manual_names)


if __name__=="__main__":
    unittest.main()
