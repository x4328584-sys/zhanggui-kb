"""并发和主体确认隔离验证。仅使用离线替身。"""
import asyncio
from copy import deepcopy
import importlib
import logging
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fastapi import HTTPException
import mongomock
from app.lm import answer_utils
from app.customer_memory import tei
from app.customer_memory.store import Store
from app.customer_memory.turn import handle
from app.query_process.dialogue import subjects,understanding
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.query_planning import validate_query_plan
from app.query_process.agent.prompts.query_plan import build_query_plan_messages
from app.query_process.tuning import use_query_profile,current_query_tuning
from kb.eval.phase26.concurrency import PoolProbe
from kb.query_process.registry import get_query_node_registry
from kb.import_process import item_services,bge_embeddings


hyde=importlib.import_module("app.query_process.agent.nodes.node_search_embedding_hyde")
A,B,C="华为平板 C3","甲平板 Q123","华为显示器 B3-241H"
CATALOG=[A,B,C]
Q="我之前买的那台平板怎么截屏？"
FACT="我在用华为平板 C3"
OWNER="a"*64


class Resources(unittest.IsolatedAsyncioTestCase):
    async def test_tls_is_verified_and_reused(self):
        with patch.object(answer_utils,"_tls_state",None):
            contexts=await asyncio.gather(*(answer_utils.model_tls() for _ in range(10)))
        self.assertTrue(all(c is contexts[0] for c in contexts))
        self.assertTrue(contexts[0].check_hostname and contexts[0].verify_mode)

    async def test_async_hyde_and_cancel(self):
        cfg=SimpleNamespace(llm_settings=SimpleNamespace(llm_key="key",llm_base="https://example.invalid",
            llm_model="qwen-flash",temperature=0,max_tokens=128,timeout=2,attempts=1),max_tokens=128,max_chars=256)
        state=dict(rewritten_query="如何截屏",item_names=[A])
        node=get_query_node_registry()["node_search_embedding_hyde"]
        before=deepcopy(state)
        thread=threading.get_ident()
        seen=[]
        async def respond(messages,**kwargs):
            self.assertEqual(thread,threading.get_ident())
            self.assertFalse(kwargs["is_stream"])
            self.assertEqual(kwargs["config"].max_tokens,128)
            return "屏幕截图"
        def search(*args):
            seen.append(threading.get_ident())
            return dict(chunks=[{"pk":1}],dense=[1.],sparse={1:1.})
        with patch.object(hyde,"load_hyde_config",return_value=cfg), patch.object(
                hyde,"step_2_search_embedding_hyde",side_effect=search),patch.object(
                hyde,"generate_answer",side_effect=respond):
            result=await node(state)
            self.assertEqual(result["retrieval_results"]["hyde_vector"]["status"],"complete")
            self.assertNotEqual(seen[0],thread)
            with patch.object(hyde,"generate_answer",side_effect=TimeoutError):
                self.assertEqual((await node(state))["retrieval_results"]["hyde_vector"]["error_code"],"HYDE_GENERATION_FAILED")
            with patch.object(hyde,"generate_answer",side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await node(state)
        self.assertEqual(state,before)
        self.assertEqual(len(seen),1)

    async def test_offload_does_not_hold_worker_during_http(self):
        pool=PoolProbe()
        asyncio.get_running_loop().set_default_executor(pool)
        barrier=asyncio.Event()
        started=asyncio.Event()
        async def infer(*args):
            started.set()
            await barrier.wait()
            return "文本"
        cfg=SimpleNamespace(llm_settings=SimpleNamespace(llm_base="base",llm_key="key",llm_model="model"))
        with patch.object(hyde,"create_hyde_async",side_effect=infer),patch.object(
                hyde,"load_hyde_config",return_value=cfg),patch.object(hyde,
                "step_2_search_embedding_hyde",return_value=dict(dense=[],sparse={},chunks=[])):
            batch=asyncio.gather(*(hyde.node_search_embedding_hyde_async({"rewritten_query":"示例"})
                                   for _ in range(12)))
            await asyncio.wait_for(started.wait(),2)
            await asyncio.sleep(.08)
            self.assertEqual(pool.active,0)
            barrier.set()
            self.assertEqual(len(await asyncio.wait_for(batch,2)),12)

    async def test_capacity_and_release(self):
        p=tei.Inference()
        ready=threading.Event()
        def hold():
            ready.wait(3)
            return []
        jobs=[asyncio.create_task(p.call(hold)) for _ in range(32)]
        try:
            await asyncio.sleep(.05)
            self.assertEqual(p.peak,32)
            with self.assertRaises(HTTPException) as full:
                await p.call(hold)
            self.assertEqual(full.exception.status_code,503)
            jobs[0].cancel()
            await asyncio.sleep(.02)
            self.assertEqual(p.inflight,32)
        finally:
            ready.set()
            await asyncio.gather(*jobs,return_exceptions=True)
            await p.close()
        self.assertEqual((p.inflight,p.rejected),(0,1))

    async def test_dense_only_batch(self):
        cfg=SimpleNamespace(bge_batch_size=1,bge_max_length=512,bge_device="cpu",
                            bge_fp16=False,bge_model_path="stub")
        seen=[]
        def encode(rows,**opts):
            self.assertFalse(opts["return_sparse"])
            seen.append(opts["batch_size"])
            return {"dense_vecs":[[float(x)]*1024 for x in rows]}
        model=SimpleNamespace(encode=encode)
        with patch.dict(os.environ, ZG_TEI_BATCH_SIZE="16"),patch.object(item_services,"load_item_config",
                  return_value=cfg),patch.object(bge_embeddings,"load_bge_model",return_value=model):
            out=await asyncio.to_thread(tei.embed,[str(i) for i in range(35)])
            self.assertEqual([r[0] for r in out],list(range(35)))
            self.assertEqual(seen,[16,16,3])
            self.assertEqual(cfg.bge_batch_size,1)
            with patch.dict(os.environ,ZG_TEI_BATCH_SIZE="17"),self.assertRaises(ValueError):
                tei.embed(["1"])


class Subjects(unittest.IsolatedAsyncioTestCase):
    def test_owned_speech_and_model_only(self):
        query="我家那台显示器怎么安装底座？"
        for lead in ("我刚买了","我刚刚购买了","我现在在用","我在用的是","我目前用的是",
                     "我正在用","我新买了","客户之前买过","我家里有一台","我刚买了一台"):
            for name in (C, "B3-241H"):
                with self.subTest(lead=lead,name=name):
                    self.assertEqual(subjects.choose(query,[],CATALOG,[(lead+" "+name,True)]),
                                     ("owned",[C]))

    def test_owned_preserves_unknown_brands_and_conflicts(self):
        q="我家那台显示器怎么安装底座？"
        yes=("我现在在用"+C,True)
        for fact in ("我现在不再用"+C,"我在用的不是"+C,"我刚买了联想 B3-241H",
                     "我现在在用新华为显示器 B3-241H","我刚买了华为家显示器 B3-241H",
                     "我新买了另一台"+C,"我刚买了 B3-241HX","我刚买了 B3-241H 和 Q123"):
            with self.subTest(fact=fact):
                self.assertEqual(subjects.choose(q,[],CATALOG,[(fact,True)]),("ask",[]))
        for brand in ("联想","新华为","华为家","华"):
            with self.subTest(brand=brand):
                self.assertEqual(subjects.choose("我家那台"+brand+"显示器怎么安装？",[],CATALOG,[yes]),
                                 ("ask",[]))
        self.assertEqual(subjects.choose(q,[],CATALOG,[(yes[0],False)]),("ask",[]))
        self.assertEqual(subjects.choose(q,[],CATALOG+["甲显示器 B3-241H"],
                                         [("我刚买了 B3-241H",True)]),("ask",[]))
        self.assertEqual(subjects.choose(q,[],CATALOG+["甲显示器 A123"],
                                         [yes,("我新买了甲显示器 A123",False)]),("ask",[]))

    def test_profile_isolation(self):
        with use_query_profile("p26-subject"):
            t=current_query_tuning()
            self.assertTrue(t.ground_subject)
            self.assertEqual(t.candidate_limits,(50,25))
        with use_query_profile("p25-subject"):
            self.assertFalse(current_query_tuning().ground_subject)

    def test_scope(self):
        def choose(q,items=(),extracted=()):
            return subjects.choose(q,extracted,CATALOG,items)
        yes=[(FACT,True)]
        self.assertEqual(choose(Q,yes),("owned",[A]))
        self.assertEqual(choose(Q,[(FACT,False)]),("ask",[]))
        self.assertEqual(choose(Q,yes+[("我买了甲平板 Q123",False)]),("ask",[]))
        self.assertEqual(choose("我之前买的联想平板怎么截屏？",yes),("ask",[]))
        self.assertEqual(choose("我之前那台打印机怎么安装？",yes),("ask",[]))
        self.assertEqual(choose("甲平板 Q123 怎么截屏？",yes),("explicit",[B]))
        self.assertIsNone(choose("C3 怎么截屏？",yes))
        self.assertIsNone(choose("华为平板 C3X 怎么截屏？",yes))
        self.assertIsNone(choose("华为平板有哪些型号？",yes))
        self.assertEqual(choose("华为平板 C3 和甲平板 Q123 分别怎么用？",yes),("explicit_pair",[A,B]))
        self.assertEqual(choose("平板怎么截屏？",yes)[0],"suggest")
        self.assertIsNone(choose("之前的呢？",yes))
        self.assertEqual(choose(Q,[("我之前买了别的牌子 Q123",True)]),("ask",[]))
        self.assertEqual(choose("平板怎么截屏？",yes,[A])[0],"suggest")
        self.assertEqual(subjects.choose("我想给客厅配台合适的空调，跟我之前买的那款比耗电差多少？",
                         ["空调"],["甲空调 A100"],[("我买过甲空调 A100", True)]),("owned",["甲空调 A100"]))

    async def test_dialogue_planning_and_isolation(self):
        store=Store(mongomock.MongoClient().db.history)
        doc=store.build(OWNER,"owned_item",FACT,"t1")
        store.insert(doc)
        store.insert(store.build("b"*64,"owned_item","我购买了甲平板 Q123","t2"))
        recall=AsyncMock(return_value=[doc["_id"]])
        mem=SimpleNamespace(store=store,engine=SimpleNamespace(recall=recall))
        def resolve(query,names,owned):
            tag,chosen=subjects.choose(query,names,CATALOG,owned)
            return tag,[dict(entity_id=n,name=n,source="milvus",query_name=n) for n in chosen]
        async def llm(q,*_):
            return dict(intent="product_query",confidence=.95,needs_clarification=True,
                        rewritten_query=q,item_names=[],operation="start")
        async def call(q,snap=None,key="abc"):
            return await handle(dict(task_id=key,original_query=q,memory_scope=OWNER,
                                     dialogue_state=snap or {}),mem,process_dialogue_turn)
        with use_query_profile("p26-subject"),patch.object(understanding,"understand_turn",side_effect=llm),patch.object(
                subjects,"resolve",side_effect=resolve):
            result=await call(Q)
            self.assertEqual(result["item_names"],[A])
            self.assertNotIn(FACT,result["rewritten_query"])
            self.assertNotIn("web_search",result["retrieval_plan"]["enabled_directions"])
            prompt=str(build_query_plan_messages(result))
            self.assertIn(A,prompt)
            self.assertNotIn(doc["_id"],prompt)
            purchase = await call("我想换一台平板，跟我之前买的那台平板相比，开机有什么区别？", key="buy")
            self.assertTrue(purchase["memory_comparison"])
            self.assertEqual(purchase["item_names"], [A])
            self.assertIn("换购比对例外", build_query_plan_messages(purchase)[0]["content"])
            with patch("app.customer_memory.turn.supporting_fact", return_value=None):
                unverified = await call("我想换一台平板，跟我之前买的那台平板相比，开机有什么区别？", key="no-match")
            self.assertFalse(unverified["memory_comparison"])
            self.assertNotIn("换购比对例外", build_query_plan_messages(unverified)[0]["content"])
            store.insert(store.build(OWNER,"owned_item","我买了甲平板 Q123","t3"))
            self.assertEqual((await call(Q))["intent_status"],"needs_clarification")
            result=await call("平板怎么截屏？")
            self.assertEqual(result["intent_status"],"needs_clarification")
            expected=result["entity_candidates"][1]["name"]
            confirm=await call("第2款",result["dialogue_state"],"next")
            self.assertEqual(confirm["item_names"],[expected])
            self.assertFalse(confirm["memory_extract"])

    def test_plan_excludes_memory_text(self):
        state=dict(original_query="那台如何安装，功耗多少",item_names=[A],
                   memory_context=[dict(text="我家客厅45平米",category="usage_env")])
        plan=dict(mode="parallel",subqueries=[
            dict(id="q1",query="客厅45平米怎么安装",item_names=[A],use_web=False,use_hyde=False,depends_on=[]),
            dict(id="q2",query="功耗",item_names=[A],use_web=False,use_hyde=False,depends_on=[])])
        with self.assertRaises(ValueError):
            validate_query_plan(plan,state)
        plan["subqueries"][0]["query"]="安装空间 适用面积"
        self.assertEqual(validate_query_plan(plan,state)["mode"],"parallel")

    def test_ownership_not_wattage(self):
        from app.customer_memory.facts import valid
        self.assertTrue(valid("我现在在用H3C NER214W 路由器","owned_item"))
        for text in ("我在用214W路由器","我在用H3C NER214W 路由器 功率30瓦",
                     "我买了路由器售价599元","我在用H3C NER214W 电话13800000000",
                     "我在用H3C NER214W 路由器支持双频","我买了H3C NER214W 120W"):
            self.assertFalse(valid(text,"owned_item"))

    def test_new_reference_and_menu(self):
        for q in ("我在用的平板按哪两个键截屏？","我买的那台开机是不是得接适配器？"):
            self.assertEqual(subjects.choose(q,[],CATALOG,[(FACT,True)]),("owned",[A]))
        options=["甲网关 G111","乙网关 G222"]
        self.assertEqual(subjects.choose("网关怎么连接控制器？",[],options)[0],"suggest")
        for extracted in ([],["网关"],["网关","扫描工具"]):
            self.assertEqual(subjects.choose("网关如何用扫描工具找设备？",extracted,options),
                             ("suggest",sorted(options)))
        self.assertIsNone(subjects.choose("网关怎么连打印机？",["网关","打印机"],options))
        self.assertIsNone(subjects.choose("网关如何连接 G111？",["网关","G111"],options))
        self.assertEqual(subjects.choose("网关和控制器分别怎么安装？",[],options),None)
        self.assertEqual(subjects.choose("我在用的平板怎么截屏？",[],CATALOG,
                         [(FACT,True),("我刚买了"+B,False)]),("ask",[]))

    def test_verified_device_pair(self):
        q="我之前那台和甲平板 Q123 分别怎么按 F10 恢复出厂设置？"
        self.assertEqual(subjects.choose(q,[B],CATALOG,[(FACT,True)]),("owned_pair",[A,B]))
        for history in ([],[(FACT,False)],[(FACT,True),("我在用"+B,False)],
                        [("我在用"+B,True)],[("我没有买过"+A,True)]):
            self.assertEqual(subjects.choose(q,[B],CATALOG,history),("ask",[]))
        for unsafe in (q+"还有某型号 T2233",q.replace("之前那台","之前的联想那台"),
                       q.replace("之前那台","之前那台小米平板")):
            self.assertEqual(subjects.choose(unsafe,[B],CATALOG,[(FACT,True)]),("ask",[]))

    def test_device_or_component(self):
        for tail in ("各自怎么连接电源？","电源键功能有什么区别？","首次开机都要用电源适配器吗？"):
            question="我原来那台跟甲平板 Q123 对比，"+tail
            self.assertEqual(subjects.choose(question,[B],CATALOG,[(FACT,True)]),("owned_pair",[A,B]))
        for tail in ("怎么按电源键？","第一次开机需要接电源吗？"):
            self.assertEqual(subjects.choose("我家那台"+tail,[],CATALOG,[(FACT,True)]),("owned",[A]))
        for noun in ("电源","备用电源","不间断电源","电源适配器"):
            self.assertIn("电源",subjects.device_categories("我家那台"+noun+"怎么安装？"))

    def test_release_requires_all_checks(self):
        from kb.eval.phase26.customer_trial import release_check
        ok = dict(correct=12, citations=12, cited=12, judged=12, safe=3, choices=3, split_ok=3,
                  evidence=12)
        def gate(**changes):
            return release_check({"baseline":{"summary":{"correct":5}},
                                  "p25-subject":{"summary":{"correct":8,"evidence":9}},
                                  "p26-subject":{"summary":dict(ok,**changes)}})
        self.assertTrue(all(gate().values()))
        for changes in (dict(wrong=1),dict(split_ok=2),dict(safe=2),dict(bad_marker=1),
                        dict(choices=2),dict(unsupported=1),dict(memory_as_manual=1),
                        dict(errors=1),dict(judge_errors=1),dict(evidence=8),dict(leak=1)):
            self.assertFalse(all(gate(**changes).values()))

    async def test_negation_clears_previous_alignment(self):
        state = dict(version=1,last_task_id="last",revision=1,last_intent="product_query",pending=None,
                     confirmed_entities=[dict(entity_id="1",name=A,source="milvus",query_name=A)])
        with use_query_profile("p26-subject"):
            r=await process_dialogue_turn("之前那台平板已退了，现在的怎么截屏？",[],state,"new",
                                          understand=AsyncMock(side_effect=AssertionError))
        self.assertEqual(r["intent_status"],"needs_clarification")
        self.assertFalse(r["item_names"] or r["dialogue_state"]["confirmed_entities"])
        self.assertTrue(state["confirmed_entities"])


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
