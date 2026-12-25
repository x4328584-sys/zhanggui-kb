"""P33 离线回归。目录复核、隐私限制、补查和融合都不访问外部服务。"""
import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.query_process import latency as speed
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.state import validate_dialogue_state
from app.query_process.dialogue import subjects
from app.query_process.query_execution import build_subquery_state
from app.query_process.tuning import PROFILES, current_query_tuning, use_query_profile
from kb.query_process import registry
from kb.query_process.node_item_name_confirm import node_item_name_confirm

NAME = "示例显示器 A700"
QUESTION = NAME+" 如何恢复出厂设置？"
ITEM = dict(entity_id="abc",name=NAME,source="milvus",match_method="exact")
P33 = "p33-combined"
P32 = "p32-combined"


def turn(text=QUESTION, *, web=True):
    return dict(item_names=[NAME], confirmed_entities=[dict(ITEM)], original_query=text,
                rewritten_query=text, query_execution_mode="live",
                intent_status="clear", intent_summary="product_query",
                retrieval_plan=dict(enabled_directions=["question_vector","hyde_vector"]+(["web_search"] if web else [])))


def chunk(pk=1, body="恢复出厂设置，请进入菜单，选择恢复出厂设置并确认。"):
    return dict(pk=pk, source_chunk_id=f"s{pk}", evidence_id=f"milvus:chunks:{pk}",
                import_version="a"*32,source_type="milvus",collection_name="chunks",
                item_name=NAME,content=body,file_title="手册",score=.8)


class Profiles(unittest.TestCase):
    def test_independent_switches(self):
        base=PROFILES[P32]
        for arm,flag in (("subject","fast_subject"),("local","manual_first"),("hyde","adaptive_hyde")):
            self.assertEqual(PROFILES["p33-"+arm],replace(base,**{flag:True}))
        for policy in ("p26-subject","p31-scope","p32-dialogue"):
            with self.assertRaises(ValueError):
                replace(PROFILES[policy],fast_subject=True)
        with self.assertRaises(ValueError):
            replace(base,adaptive_hyde=1)

    def test_catalog_prefix(self):
        self.assertEqual(speed._prefix(QUESTION,[NAME]), NAME)
        self.assertEqual(speed._prefix("请问一下 A700 怎么安装？",[NAME]),NAME)
        for q in ("别家 A700 怎么安装？","A700 Pro 怎么安装？","A700X 如何重置？",
                  "A70 怎么安装？","A700 和 B800 怎么安装？","显示器怎么安装？",
                  "A700 和 XX999 怎么对比？",NAME+" 另一个未知厂商 Y2000 如何安装？"):
            self.assertIsNone(speed._prefix(q,[NAME,"示例显示器 B800"]),q)
        self.assertIsNone(speed._prefix("A700 怎么安装？",[NAME,"其它 A700"]))

    def test_manual_scope(self):
        self.assertTrue(speed.manual_only(QUESTION,turn()))
        for q in ("官网查设置","请帮我上网核实驱动","在线查一下", "这个现在多少钱", "最新固件",
                  "给我下载地址", "我想退货，售后怎么处理？","联网帮我查新功能","哪个更值得买？"):
            self.assertFalse(speed.manual_only(q,turn()))
            self.assertFalse(speed.manual_only(QUESTION,turn(q+"怎么设置？")))
        for k,v in (("confirmed_entities",[]),("intent_summary","knowledge_query"),
                    ("item_names",[]),("memory_comparison",True),
                    ("intent_status","needs_clarification"),("retrieval_plan",{})):
            self.assertFalse(speed.manual_only(QUESTION,{**turn(),k:v}))

    def test_defer_only_simple(self):
        with use_query_profile(P33):
            self.assertEqual(speed.deferred_term(turn(web=False)),"恢复出厂设置")
            self.assertFalse(speed.deferred_term(turn(web=True)))
            for tail in ("怎么设置？","接口和功耗分别是多少？","怎么恢复出厂设置，还会丢失哪些数据？",
                         "在官网查一下额定功率是多少？","我的电脑开机黑屏，怎么办？","第3个插头是什么？"):
                self.assertFalse(speed.deferred_term(turn(NAME+" "+tail,web=False)))
            for field,value in (("item_names",[]),("item_names",[NAME,"B800"]),
                        ("query_execution_mode","stub"),("retrieval_plan",{"enabled_directions":["question_vector"]}),
                        ("memory_comparison",True)):
                self.assertFalse(speed.deferred_term({**turn(web=False),field:value}))

    def test_evidence_conservative(self):
        state = turn(NAME+" 刷新率是多少？")
        def covered(d, **options):
            row = dict(status="complete",query=state["rewritten_query"],chunks=[d])
            return speed.literal_hit({**state,"retrieval_results":{"question_vector":{**row,**options}}},"刷新率")
        valid=chunk(1,"屏幕刷新率最高为 75 Hz。")
        self.assertTrue(covered(valid))
        for d in (chunk(1,"此处可查看当前刷新率"),chunk(1,"![刷新率 75](img)"),
                  {**valid,"metadata":{"headings":["目录"]}}, {**valid,"source_type":"web"},
                  {**valid,"item_name":"其它型号"}, {**valid,"import_version":""}):
            self.assertFalse(covered(d))
        self.assertFalse(covered(valid,status="skipped"))
        self.assertFalse(covered(valid,query="其它问题"))


class Control(unittest.IsolatedAsyncioTestCase):
    async def test_exact_before_llm(self):
        self.enterContext(use_query_profile(P33))
        verify=self.enterContext(patch.object(speed,"_verify_explicit",return_value=[dict(ITEM)]))
        model=AsyncMock(side_effect=AssertionError("不应请求模型"))
        initial=validate_dialogue_state({})
        result=await process_dialogue_turn(QUESTION,[dict(role="user",content="旧问题")],initial,"q1",understand=model)
        self.assertEqual(result["dialogue_state"]["revision"],1)
        self.assertEqual(initial["revision"],0)
        self.assertEqual(result["chat_history"],[])
        self.assertEqual(result["item_names"],[NAME])
        self.assertEqual(result["rewritten_query"],QUESTION)
        verify.assert_called_once()
        model.assert_not_awaited()

    async def test_contrast_is_not_comparison(self):
        snap=validate_dialogue_state({})
        verify=self.enterContext(patch.object(speed,"_verify_explicit",return_value=[dict(ITEM)]))
        self.assertIsNotNone(await speed.fast_subject(NAME+" 对比度怎么设置？",snap,()))
        self.assertIsNone(await speed.fast_subject(NAME+" 对比度与 B800 相比怎么样？",snap,()))
        verify.assert_called_once()

    async def test_one_previous_only(self):
        self.enterContext(use_query_profile(P33))
        snap = {**validate_dialogue_state({}),"last_task_id":"prev","last_intent":"product_query",
                "confirmed_entities":[dict(ITEM)]}
        verify=self.enterContext(patch.object(subjects,"verify_history_names",return_value=[dict(ITEM)]))
        rows,rewritten=await speed.fast_subject("那亮度呢？",snap,())
        self.assertEqual(rows,[ITEM])
        self.assertEqual(rewritten,NAME+" 那亮度呢？")
        verify.return_value=[{**ITEM,"entity_id":"changed"}]
        self.assertIsNone(await speed.fast_subject("那亮度呢？",snap,()))
        self.assertIsNone(await speed.fast_subject("那亮度呢？",{**snap,"confirmed_entities":[ITEM,ITEM]},()))
        self.assertIsNone(await speed.fast_subject("那亮度呢？",{**snap,"pending":{"question":"?"}},()))
        self.assertIsNone(await speed.fast_subject(QUESTION,snap,[("owned",True)]))
        self.assertEqual(verify.call_count,2)

    async def test_fallback_or_ask(self):
        self.enterContext(use_query_profile(P33))
        verify=self.enterContext(patch.object(speed,"_verify_explicit",side_effect=OSError()))
        model=AsyncMock(return_value=dict(intent="fallback", operation="start",rewritten_query="",
                                         item_names=[], confidence=1.0, needs_clarification=False))
        out=await process_dialogue_turn(QUESTION,[],{},"q2",understand=model)
        self.assertTrue(out["answer"])
        model.assert_awaited_once()
        verify.assert_called_once()
        result=await process_dialogue_turn("我分不清这台机器的型号，该看哪份手册？",[],{},"q3",understand=model)
        self.assertEqual(result["intent_status"],"needs_clarification")
        verify.assert_called_once()

    async def test_web_permissions_and_subquery(self):
        async def check(profile,q,allowed,pre_enabled=True):
            updated=turn(q)
            if not pre_enabled:
                updated["retrieval_plan"]["enabled_directions"].remove("web_search")
            with use_query_profile(profile), patch("kb.query_process.node_item_name_confirm.process_dialogue_turn",
                                                   AsyncMock(return_value=updated)):
                runtime=SimpleNamespace(context=SimpleNamespace(history_store=None,allow_web_search=allowed))
                result=await node_item_name_confirm({"original_query":q},runtime)
            task=dict(id="q1",item_names=[NAME],use_web=True,use_hyde=True)
            child=build_subquery_state(result,task,q)
            return "web_search" in child["retrieval_plan"]["enabled_directions"]
        self.assertTrue(await check(P32,QUESTION,True))
        self.assertFalse(await check(P33,QUESTION,True))
        external=NAME+" 官网查最新驱动怎么安装？"
        self.assertTrue(await check(P33,external,True))
        self.assertFalse(await check(P33,external,False))
        self.assertFalse(await check(P33,external,True,False))
        self.assertFalse(await check(P33,NAME+" 只按手册回答，怎么安装？",True))

    async def test_concurrent_context(self):
        async def check(p):
            with use_query_profile(p):
                await asyncio.sleep(0)
                return current_query_tuning().fast_subject
        self.assertEqual(await asyncio.gather(*(check(x) for x in [P32,P33]*5)),[False,True]*5)


class Fusion(unittest.IsolatedAsyncioTestCase):
    async def run_pair(self,primary,extra):
        state=turn(web=False)
        with use_query_profile(P33),patch.object(registry,"node_search_embedding_hyde_async",AsyncMock()) as model:
            waiting=await registry.node_search_embedding_hyde(state)
            model.assert_not_awaited()
            self.assertEqual(waiting["retrieval_results"]["hyde_vector"]["error_code"],"AWAIT_PRIMARY")
            state.update(waiting)
            state["retrieval_results"]["question_vector"]=dict(status="complete",query=QUESTION,chunks=primary)
            before=deepcopy(state)
            model.return_value=dict(retrieval_results={"hyde_vector":dict(status="complete",query=QUESTION,chunks=extra)},
                                    hyde_chunks=extra, query_node_trace=["node_search_embedding_hyde"])
            result=await registry._fuse(state)
            self.assertEqual(state,before)
            self.assertEqual(result["query_node_trace"],["node_rrf"])
            return model.await_count,result

    async def test_primary_hit(self):
        count,out=await self.run_pair([chunk()],[])
        self.assertEqual(count,0)
        self.assertEqual(out["retrieval_results"]["hyde_vector"]["error_code"],"PRIMARY_LITERAL_HIT")
        self.assertEqual(len(out["rrf_chunks"]),1)

    async def test_miss_fuses_both_once(self):
        count,out=await self.run_pair([chunk(1,"其他正文")],[chunk(2)])
        self.assertEqual(count,1)
        self.assertEqual({c["pk"] for c in out["rrf_chunks"]},{1,2})
        self.assertEqual(out["hyde_chunks"],[chunk(2)])
        count,out=await self.run_pair([],[chunk(3)])
        self.assertEqual((count,out["rrf_chunks"][0]["pk"]),(1,3))

    async def test_original_arms(self):
        with patch.object(registry,"node_search_embedding_hyde_async",AsyncMock()) as model:
            for p in ("p26-subject","p31-scope",P32,"p33-local","p33-subject"):
                with use_query_profile(p):
                    await registry.node_search_embedding_hyde(turn(web=False))
            self.assertEqual(model.await_count,5)


if __name__=="__main__":
    unittest.main()
