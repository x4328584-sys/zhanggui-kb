"""P26 对比确认与计划回退。仅用内存数据，模型响应均为测试替身。"""
import asyncio
from copy import deepcopy
from importlib import import_module
import json
import logging
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.query_process.dialogue.subjects import choose, device_categories, refers_to_device
from app.query_process.agent.prompts.query_plan import build_query_plan_messages
from app.query_process.query_planning import (needs_query_plan, is_scoped_comparison,
    single_query_plan, pair_fallback, split_covers_pair, validate_query_plan,
    is_open_replacement, replacement_fallback)
from app.query_process.tuning import use_query_profile

planner = import_module("app.query_process.agent.nodes.node_query_plan")
OLD = "甲电脑 AX20"
NEW = "乙电脑 BX30"
MORE = "丙电脑 CX40"
SCREEN = "丙显示器 DW55"
CAM = "甲摄像头 TZ10"
CAT = [OLD,NEW,MORE,SCREEN,CAM]
OWNED = [("我刚买了"+SCREEN,True),("我在用"+OLD,True)]
PAIR = ("owned_pair",[OLD,NEW])


def state(q):
    return dict(original_query=q, rewritten_query=q, intent_status="clear",
                item_names=[OLD,NEW],confirmed_entities=[dict(name=n) for n in (OLD,NEW)],
                query_execution_mode="live", retrieval_plan=dict(enabled_directions=["question_vector"]),
                memory_context=[dict(text="我在用"+OLD,category="owned_item",marker="M1")])


class Pairs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ctx=use_query_profile("p26-subject")
        ctx.__enter__()
        self.addCleanup(ctx.__exit__,None,None,None)

    def test_word_order(self):
        for q in (f"{NEW} 和我家那台电脑有什么区别", f"我之前的电脑跟{NEW}相比哪款更轻",
                  f"我家里在用的电脑和{NEW}一样吗", f"我家那台电脑是不是比{NEW}重",
                  f"{NEW}和我原来用的电脑差多少", f"我之前的电脑与{NEW}谁更便宜",
                  f"我家那台与{NEW}各自怎么开机",f"{NEW}和我之前那台分别支持什么接口"):
            with self.subTest(q=q):
                self.assertTrue(needs_query_plan(state(q)))
                self.assertTrue(refers_to_device(q))
                self.assertEqual(choose(q,["电脑",NEW],CAT,OWNED),PAIR)

    def test_multi_category(self):
        q=f"我家那台电脑和{NEW}相比谁更轻？"
        self.assertEqual(choose(q,[],CAT,OWNED+[("我买了"+CAM,True)]),PAIR)
        for more in ([("我买了"+MORE,True)],[("我买了"+MORE,False)]):
            self.assertEqual(choose(q,[],CAT,OWNED+more),("ask",[]))
        for items in ([], OWNED[:1], [OWNED[0],(OWNED[1][0],False)]):
            self.assertEqual(choose(q,[],CAT,items),("ask",[]))
        self.assertEqual(choose(q.replace("电脑和","丙电脑和"),[],CAT,OWNED),("ask",[]))

    def test_component_and_standalone(self):
        for part in ("硬盘","显卡","电源","摄像头","传感器","控制器","处理器","电机","耳机"):
            self.assertIn(part,device_categories("我的"+part+"怎么安装"))
            q=f"我家那台电脑和{NEW}的{part}有什么区别？"
            self.assertEqual(choose(q,[part,NEW],CAT,OWNED),PAIR)
            self.assertEqual(choose(f"我家那台{part}和{NEW}有什么区别",[],CAT,OWNED),("ask",[]))
        self.assertEqual(choose(f"{OLD}和{NEW}这两款电脑的处理器/硬盘/摄像头有什么区别？",
                                [],CAT,OWNED),("explicit_pair",[OLD,NEW]))
        self.assertEqual(choose(f"{NEW}与我之前的电脑硬盘差多少",["我之前的电脑",NEW],CAT,OWNED),PAIR)
        self.assertEqual(choose(f"{NEW}和我家里在用的电脑的移动硬盘接口一样吗",[],CAT,OWNED),PAIR)
        for part in ("移动硬盘","耳机","摄像头"):
            self.assertEqual(choose(f"{NEW}与{OLD}分别如何外接{part}",[],CAT,OWNED),
                             ("explicit_pair",[NEW,OLD]))
        self.assertIn("摄像头",device_categories("我家那台电脑和我的摄像头能连吗"))
        self.assertIn("耳机",device_categories("我的耳机怎么连接"))
        self.assertEqual(choose("我家那台摄像头怎么安装？",[],CAT,OWNED+[("我买了"+CAM,True)]),
                         ("owned",[CAM]))

    def test_conflict(self):
        for q in (f"我之前的丁牌电脑和{NEW}差多少？", f"我家那台已退了，和{NEW}有什么区别？",
                  f"{OLD}与{NEW}以及 YY777 有什么区别",f"{OLD}和{NEW}与{MORE}谁更轻？",
                  f"我家那台电脑和{NEW}、MX988相比谁更轻？"):
            self.assertEqual(choose(q,[],CAT,OWNED),("ask",[]))
        self.assertEqual(choose(f"我家那台电脑和{NEW}一样吗",["丁牌电脑"],CAT,OWNED),("ask",[]))

    def test_open(self):
        q="我想换一台电脑，跟我之前在用的电脑相比谁更省电？"
        self.assertEqual(choose(q,["电脑"],CAT,OWNED),("owned",[OLD]))
        s=state(q)
        s.update(item_names=[OLD],memory_comparison=True)
        self.assertTrue(needs_query_plan(s))
        self.assertFalse(is_scoped_comparison(s))
        self.assertRaises(ValueError,pair_fallback,s)

    async def test_replacement_fallback(self):
        s=state("我想换一台电脑，跟我以前的相比，开机有什么区别？")
        s.update(memory_comparison=True,item_names=[OLD],confirmed_entities=[dict(name=OLD)])
        s["memory_context"][0]["confirmed_item"]=OLD
        with patch.object(planner,"load_query_plan_config",return_value=SimpleNamespace(timeout=1)), \
             patch.object(planner,"generate_answer",return_value=json.dumps(single_query_plan(s))):
            out=await planner.node_query_plan(s)
        self.assertEqual([t["item_names"] for t in out["query_plan"]["subqueries"]],[[],[OLD]])
        self.assertNotIn(OLD,out["query_plan"]["subqueries"][0]["query"])

    def test_catalog_exception_requires_verified_open_replacement(self):
        s = state("我想换一台电脑，跟我以前的相比，开机有什么区别？")
        s.update(memory_comparison=True, item_names=[OLD], confirmed_entities=[dict(name=OLD)])
        fact = dict(s["memory_context"][0], confirmed_item=OLD)
        s["memory_context"] = [fact]
        before = deepcopy(s)
        valid = replacement_fallback(s)
        self.assertEqual(validate_query_plan(valid, s), valid)
        self.assertIn("换购比对例外", build_query_plan_messages(s)[0]["content"])
        self.assertEqual([q["item_names"] for q in valid["subqueries"]], [[], [OLD]])
        for bad in (dict(s, memory_comparison=False), dict(s, memory_context=[]),
                    dict(s, memory_context=[dict(fact, confirmed_item=MORE)]),
                    dict(s, memory_context=[dict(fact, category="buying_pref")]),
                    dict(s, original_query="我之前那台电脑和其他电脑的区别？"),
                    dict(s, original_query=f"换成{NEW}跟我之前那台电脑相比如何？"),
                    dict(s, confirmed_entities=[dict(name=NEW)]),
                    dict(s, item_names=[OLD, NEW])):
            with self.subTest():
                self.assertFalse(is_open_replacement(bad))
                self.assertNotIn("换购比对例外", build_query_plan_messages(bad)[0]["content"])
                self.assertRaises(ValueError, validate_query_plan, valid, bad)
                self.assertRaises(ValueError, replacement_fallback, bad)
        for step, edit in ((0, dict(query="电脑开机")), (0, dict(query="推荐" + OLD)),
                           (0, dict(query="推荐电脑", use_web=True)),
                           (1, dict(query="选购新设备", item_names=[]))):
            invalid = deepcopy(valid)
            invalid["subqueries"][step].update(edit)
            self.assertRaises(ValueError, validate_query_plan, invalid, s)
        self.assertEqual(s, before)

    def test_operating_modes_and_negated_purchases_keep_old_scope(self):
        s = state("我想换一台电脑，跟我以前的相比，开机有什么区别？")
        s.update(memory_comparison=True, item_names=[OLD], confirmed_entities=[dict(name=OLD)])
        s["memory_context"][0]["confirmed_item"] = OLD
        plan = replacement_fallback(s)
        for profile in ("baseline", "p26-subject", "p32-combined"):
            with use_query_profile(profile):
                for question in ("切换到节能模式，跟标准模式相比有什么区别？",
                                 "我之前那台电脑切换到节能模式，跟标准模式相比有什么区别？",
                                 "我不打算换购，之前那台电脑两种模式有什么区别？",
                                 "我想换一款浏览器，跟我以前的相比，启动速度有什么区别？",
                                 "推荐一款电脑壁纸，跟我之前用的相比如何？",
                                 "我想换一款壁纸，跟我以前电脑的壁纸相比有什么区别？",
                                 "我之前那台电脑的推荐设置和标准模式相比如何？"):
                    with self.subTest(profile=profile, question=question):
                        current = dict(s, original_query=question, rewritten_query=question)
                        self.assertNotIn("换购比对例外", build_query_plan_messages(current)[0]["content"])
                        self.assertRaises(ValueError, validate_query_plan, plan, current)
                for question in ("我想换台电脑，跟我以前的相比谁更轻？",
                                 "换一款更轻的笔记本电脑，跟我以前的相比如何？",
                                 "推荐一台电脑，和我之前那台有什么区别？"):
                    current = dict(s, original_query=question, rewritten_query=question)
                    self.assertIn("换购比对例外", build_query_plan_messages(current)[0]["content"])

    def test_legacy_flag_cannot_open_ordinary_or_mismatched_comparison(self):
        s = state("我想换一台电脑，跟我以前的相比，开机有什么区别？")
        s.update(memory_comparison=True, item_names=[OLD], confirmed_entities=[dict(name=OLD)])
        s["memory_context"][0]["confirmed_item"] = OLD
        plan = replacement_fallback(s)
        with use_query_profile("baseline"):
            self.assertEqual(validate_query_plan(plan, s), plan)
            for query in ("我之前那台电脑跟其他电脑有什么区别？", f"换一台电脑跟{NEW}相比如何？"):
                self.assertRaises(ValueError, validate_query_plan, plan, dict(s, original_query=query))

    def test_scope_guards(self):
        q=f"{OLD}和{NEW}有什么区别？"
        s=state(q)
        for edit in [dict(confirmed_entities=[]),dict(item_names=[OLD,OLD]),dict(item_names=[OLD]),
                     dict(memory_comparison=True),dict(item_names=[OLD,NEW,MORE])]:
            self.assertFalse(is_scoped_comparison(dict(s,**edit)))
        with patch.dict(os.environ,QUERY_PLAN_ENABLED="0"):
            self.assertFalse(needs_query_plan(s))
        for profile in ("baseline","p25-subject"):
            with use_query_profile(profile):
                self.assertFalse(is_scoped_comparison(s))
                self.assertFalse(needs_query_plan(s))

    async def test_fallback(self):
        s=state(f"我之前的电脑和{NEW}的硬盘容量差多少？")
        default=single_query_plan(s)
        good=pair_fallback(s)
        self.assertEqual(validate_query_plan(good,s),good)
        merged=deepcopy(good)
        merged["subqueries"][0]["item_names"]=[OLD,NEW]
        missing=deepcopy(good)
        missing["subqueries"][1]["item_names"]=[OLD]
        swapped=deepcopy(good)
        swapped["subqueries"][1]["query"]=OLD+" 的硬盘"
        before=deepcopy(s)
        for output in [default,{},merged,missing,swapped,TimeoutError(),ValueError()]:
            async def model(*args,**kwargs):
                if isinstance(output,Exception):
                    raise output
                return json.dumps(output)
            with patch.object(planner,"load_query_plan_config",return_value=SimpleNamespace(timeout=1)), \
                 patch.object(planner,"generate_answer",model):
                result=await planner.node_query_plan(s)
            self.assertIn("QUERY_PLAN_FALLBACK",result["retrieval_warnings"])
            plan=result["query_plan"]
            self.assertEqual(plan,good)
            self.assertEqual([t["item_names"] for t in plan["subqueries"]],[[OLD],[NEW]])
            for t in plan["subqueries"]:
                self.assertIn("硬盘",t["query"])
                self.assertNotIn("我在用",t["query"])
                self.assertFalse(t["use_web"] or t["use_hyde"])
            self.assertTrue(split_covers_pair(plan,[OLD,NEW]))
            self.assertEqual(s,before)

    async def test_cancel(self):
        with patch.object(planner,"load_query_plan_config",return_value=SimpleNamespace(timeout=5)), \
             patch.object(planner,"generate_answer",side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await planner.node_query_plan(state(f"{OLD}和{NEW}区别"))


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
