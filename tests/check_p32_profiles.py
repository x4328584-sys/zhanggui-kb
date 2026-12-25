"""P32 单变量配置、隐私边界和客户事实回归，完全离线。"""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.customer_memory.facts import candidates, valid
from app.customer_memory.manual_settings import verified_question
from app.customer_memory.turn import handle
from app.query_process.tuning import PROFILES, current_query_tuning, use_query_profile
from app.query_process.dialogue.state import validate_dialogue_state

PRODUCT = "Example A700"
QUESTION = PRODUCT + " BIOS 里如何打开开机密码检查，怎么保存设置？"


class Isolation(unittest.TestCase):
    def test_profile_deltas(self):
        base = PROFILES["p31-scope"]
        for arm in ("answer", "dialogue", "retrieval"):
            self.assertEqual(PROFILES["p32-"+arm],replace(base,**{arm+"32":True}))
        self.assertEqual(PROFILES["p32-combined"],replace(base,answer32=True,retrieval32=True,dialogue32=True))
        with self.assertRaises(ValueError):
            replace(PROFILES["p26-subject"],answer32=True)
        for key,p in PROFILES.items():
            if p and key.startswith("p33-"):
                self.assertEqual(replace(p,fast_subject=False,manual_first=False,adaptive_hyde=False),
                                 PROFILES["p32-combined"])
            elif p and not key.startswith("p32-"):
                self.assertFalse(p.answer32 or p.dialogue32 or p.retrieval32)
        with use_query_profile("p26-subject"):
            with use_query_profile("p32-combined"):
                self.assertTrue(current_query_tuning().dialogue32)
            self.assertEqual(current_query_tuning(), PROFILES["p26-subject"])

    def test_volume(self):
        text = "我办公室有20个人，每个月打印3000页。"
        with use_query_profile("p31-scope"):
            self.assertEqual(len(candidates(text)),1)
        with use_query_profile("p32-dialogue"):
            self.assertEqual(candidates(text),["我办公室有20个人","每个月打印3000页"])
            self.assertTrue(valid("月印3000页","usage_env"))
            for s in ("月印3000页吗？","据说月印3000页","月印3000页，收货","月印3000元","月印3000页密码"):
                self.assertFalse(valid(s,"usage_env"))

    def test_only_verified_menu_language(self):
        self.assertTrue(verified_question(QUESTION,[PRODUCT]))
        self.assertTrue(verified_question(PRODUCT+" 使用用户密码进入 UEFI 能否修改其他设置？",[PRODUCT]))
        self.assertFalse(verified_question(QUESTION,[]))
        for q in ("密码是测试值，","密码：示例，","验证码12345，","密码 abc，","密码 １２３，",
                  "地址，","密码=BIOS，","密码是开机，","密码为管理员，","密码 3D，","密钥，","密码设为用户，"):
            self.assertFalse(verified_question(QUESTION+q,[PRODUCT]))
        with use_query_profile("p32-combined"):
            self.assertEqual(candidates(QUESTION),[])


class LocalOnly(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_never_forwarded(self):
        dialogue = AsyncMock(side_effect=AssertionError("unexpected model"))
        memory = SimpleNamespace(store=Mock(),engine=SimpleNamespace(recall=AsyncMock()))
        with use_query_profile("p32-retrieval"),patch("app.customer_memory.manual_settings._read_question",return_value=""):
            result=await handle(dict(memory_scope="s", task_id="item-01",original_query=QUESTION+"密码为示例"),memory,dialogue)
        self.assertFalse(result["memory_extract"] or result["item_names"] or result["original_query"])
        self.assertNotIn("示例",result["answer"])
        dialogue.assert_not_awaited()
        memory.engine.recall.assert_not_awaited()
        memory.store.active.assert_not_called()

    async def test_approved_no_memory_or_web(self):
        dialogue=AsyncMock(return_value=dict(dialogue_state=validate_dialogue_state({}),
                           retrieval_plan=dict(enabled_directions=["question_vector","web_search"])))
        memory = SimpleNamespace(store=Mock(),engine=SimpleNamespace(recall=AsyncMock()))
        with use_query_profile("p32-combined"),patch("app.customer_memory.manual_settings._read_question",return_value=QUESTION):
            result=await handle(dict(memory_scope="s", task_id="item-02",original_query=QUESTION,
                                 chat_history=[dict(role="user",content="unrelated")]),memory,dialogue)
        self.assertFalse(result["chat_history"] or result["memory_extract"] or result["memory_context"])
        self.assertTrue(result["memory_control"])
        self.assertEqual(result["retrieval_plan"]["enabled_directions"],["question_vector"])
        self.assertEqual(dialogue.await_args.args[:2],(QUESTION,[]))
        memory.engine.recall.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
