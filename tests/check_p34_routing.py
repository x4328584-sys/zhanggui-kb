"""快速确认应只服务可确定的简单问句。所有测试使用虚构目录，不调用网络。"""
import os
import unittest
from unittest.mock import patch

from app.query_process import latency as speed
from app.query_process.dialogue.state import validate_dialogue_state
from app.query_process.tuning import PROFILES, current_query_tuning, use_query_profile


DISPLAY = "示例显示器 A700"
OTHER = "示例显示器 B800"
SERIES = "示例 L710/L720"
CATALOG = [DISPLAY, OTHER, SERIES]


class Scope(unittest.TestCase):
    def test_simple(self):
        for question in ("请问一下 A700 怎么安装？", "A700 亮度怎么设置？",
                         DISPLAY+" 对比度怎么设置？", DISPLAY+" 如何恢复出厂设置？",
                         DISPLAY+" 底座怎么安装？", "A700 刷新率是多少？"):
            with self.subTest(question=question):
                self.assertEqual(speed._prefix(question,CATALOG),DISPLAY)

    def test_conditions_and_extra_actions(self):
        for tail in ("怎么安装，拆卸也说说？", "怎么安装？还需要转接线吗？",
                     "如何恢复出厂设置，设置会丢吗？", "亮度和对比度怎么设置？",
                     "底座装不上怎么处理？", "按第一个图示怎么连线？",
                     "如果连着相机，如何调亮度？", "在睡眠模式下指示灯如何闪烁？",
                     "关机时电源灯是白色吗？", "外接另一台机器时亮度怎么调？",
                     "如何连接电脑并用它给手机供电？", "默认亮度设置与上一台一样吗？"):
            with self.subTest(tail=tail):
                self.assertIsNone(speed._prefix(DISPLAY+" "+tail,CATALOG))

    def test_series_and_uncertain_scope(self):
        for q in (SERIES+" 怎么安装？", "L710 怎么安装？","L720 亮度怎么设置？",
                  "A700 和 B800 分别如何安装？","A700A 怎么安装？","A700 Pro 怎么安装？",
                  "A700 与上次买的相比怎么安装？","A700 不是我要问的型号，怎么安装？"):
            with self.subTest(q=q):
                self.assertIsNone(speed._prefix(q,CATALOG))

    def test_local_profile_does_not_defer_or_skip_intent(self):
        with use_query_profile("p33-local"):
            flags=current_query_tuning()
            self.assertTrue(flags.manual_first)
            self.assertFalse(flags.adaptive_hyde or flags.fast_subject)
        with use_query_profile("p32-combined"):
            self.assertEqual(current_query_tuning(),PROFILES["p32-combined"])
            self.assertFalse(current_query_tuning().manual_first)

    def test_only_ordinary_production_inherits_manual_priority(self):
        with patch.dict(os.environ,RAG_QUERY_PROFILE="p32-combined",ZG_P32_MANUAL_FIRST="1"):
            self.assertEqual(current_query_tuning(),PROFILES["p33-local"])
            for p in ("p32-combined","p26-subject","p33-subject","baseline"):
                with use_query_profile(p):
                    self.assertEqual(current_query_tuning(),PROFILES[p])
            self.assertEqual(current_query_tuning(),PROFILES["p33-local"])
            os.environ["RAG_QUERY_PROFILE"]="p26-subject"
            self.assertEqual(current_query_tuning(),PROFILES["p26-subject"])
            os.environ.pop("RAG_QUERY_PROFILE")
            self.assertIsNone(current_query_tuning())
            os.environ.update(RAG_QUERY_PROFILE="p32-combined",ZG_P32_MANUAL_FIRST="0")
            self.assertEqual(current_query_tuning(),PROFILES["p32-combined"])

    def test_manual_keeps_requested_sources(self):
        def intent(text):
            return dict(item_names=[DISPLAY],intent_summary="product_query",intent_status="clear",
                        confirmed_entities=[dict(source="milvus",name=DISPLAY)],
                        rewritten_query=text,retrieval_plan=dict(enabled_directions=["question_vector","web_search"]))
        q=DISPLAY+" 怎么安装？"
        self.assertTrue(speed.manual_only(q,intent(q)))
        for s in ("去官网查","联网查一下","查一下最新驱动","看网页教程","目前价格","看看保修政策",
                  "去第三方网站","找最新版本","实时查","问下售后","搜索全网","用百度查"):
            self.assertFalse(speed.manual_only(s+q,intent(q)))
            self.assertFalse(speed.manual_only(q,intent(s+q)))


class Followup(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_topic_in_existing_conversation_is_understood_first(self):
        previous=dict(entity_id="abc",name=OTHER,source="milvus",match_method="exact")
        snap={**validate_dialogue_state({}),"last_task_id":"task","last_intent":"product_query",
              "confirmed_entities":[previous]}
        with patch.object(speed,"_verify_explicit",return_value=[previous]) as verify:
            self.assertIsNone(await speed.fast_subject(DISPLAY+" 亮度怎么设置？",snap,()))
            verify.assert_not_called()
        with patch.object(speed.subjects,"verify_history_names",return_value=[previous]):
            self.assertIsNotNone(await speed.fast_subject("那亮度呢？",snap,()))
            self.assertIsNone(await speed.fast_subject("上一台的亮度呢？",snap,()))


if __name__=="__main__":
    unittest.main()
