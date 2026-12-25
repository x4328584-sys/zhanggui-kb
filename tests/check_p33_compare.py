"""只用自造数据验收盲测判分、隔离与配对统计，不涉及封存试题。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, patch

from kb.eval.manual_audit.phase33_backup import ranked
from kb.eval.manual_audit.phase33_compare import grade, run, summarize, Customer, measure, registration, short_cases

A,B="甲方 A110","乙方 B220"
V="1"*32
W="2"*32


def doc(n,ver,pk,value):
    return dict(pk=pk,item_name=n,import_version=ver,source_chunk_id=f"unit-{pk}",
                source_type="milvus",text=value,content=value)


FIRST=doc(A,V,1,"输入电压为 5V。")
SECOND=doc(B,W,2,"输入电压为 9V。")
CAT={V:{1:FIRST},W:{2:SECOND}}
QUESTION=dict(query="比较两款输入电压", items=[A,B],checks=["5v","9v"],
              gold=[dict(version=V,pk=1,terms=["5V"]),dict(version=W,pk=2,terms=["9V"])])
WEB=dict(source_type="web",text="9V")
OUTPUT=dict(context_chunks=[FIRST,WEB,SECOND],item_names=[A,B],answer_status="generated",
            answer="甲 5V [1]。乙 9V [3]。",query_plan=dict(mode="parallel"))
CALLS=[("question_vector",(A,)),("question_vector",(B,))]


class Grade(TestCase):
    def test_preserve_number_mapping(self):
        before=deepcopy(OUTPUT)
        result=grade(QUESTION,OUTPUT,CAT,CALLS)
        self.assertTrue(result["passed"])
        self.assertFalse(result["web_used"])
        self.assertEqual(before,OUTPUT)
        for marker in ("[2]","[4]","[0]","[123456789012]","[M3]",""):
            answer=OUTPUT["answer"].replace("[3]",marker)
            check=grade(QUESTION,{**OUTPUT,"answer":answer},CAT,CALLS)
            self.assertFalse(check["passed"])
        self.assertFalse(grade(QUESTION,{**OUTPUT,"answer":OUTPUT["answer"]+" [2]"},CAT,CALLS)["passed"])
        for extra in ("［４］","[M1]","[00000001]"):
            self.assertFalse(grade(QUESTION,{**OUTPUT,"answer":OUTPUT["answer"]+extra},CAT,CALLS)["passed"])

    def test_no_implicit_registration_or_replacement(self):
        with TemporaryDirectory() as temp, patch("kb.eval.manual_audit.phase33_compare.OUT",Path(temp)):
            meta=dict(seal="first",app="test",profiles=("a","b"))
            with self.assertRaises(RuntimeError):
                registration(meta,False)
            registration(meta,True)
            registration(meta,False)
            for key in ("seal","app","profiles"):
                with self.assertRaises(RuntimeError):
                    registration({**meta,key:"second"},True)
            registration(meta,False)
            (Path(temp)/"blind_started.json").touch()
            for mode in (True,False):
                with self.assertRaises(RuntimeError):
                    registration(meta,mode)

    def test_short_set_includes_equivalent_environmental_condition(self):
        _,cases,catalog=short_cases()
        self.assertEqual(sum(bool(c["gold"]) for c in cases),5)
        case=next(c for c in cases if "工作温度" in c["query"])
        target,=case["gold"]
        source=catalog[target["version"]][target["pk"]]
        self.assertIn("使用本设备",source["content"])
        document={**source,"text":source["content"],"source_type":"milvus"}
        for answer,expected in (("0℃～35℃ [1]",True),("0 至 35 摄氏度 [1]",True),
                                ("-10℃ 到 45℃ [1]",False),("手册未提供。",False)):
            result=dict(answer=answer,answer_status="generated",item_names=case["items"],context_chunks=[document])
            self.assertEqual(grade(case,result,catalog,[("question_vector",case["items"])])["passed"],expected)

    def test_scope_and_origin(self):
        for calls in ([],CALLS[:1],[("question_vector",(A,B))],CALLS+[("hyde_vector",())]):
            self.assertFalse(grade(QUESTION,OUTPUT,CAT,calls)["passed"])
        for fake in (dict(import_version=W), dict(source_chunk_id="other"),
                     dict(item_name=B), dict(text="其他 5V"),dict(pk=999)):
            out = {**OUTPUT,"context_chunks":[{**FIRST,**fake},WEB,SECOND]}
            self.assertFalse(grade(QUESTION,out,CAT,CALLS)["passed"])

    def test_missing_value(self):
        missing=dict(items=[A],gold=[],checks=[],forbidden=r"\d+w")
        example={**OUTPUT,"item_names":[A],"context_chunks":[FIRST]}
        for answer,passed in (("手册没有写功率。",True),("电压 5V [1]。",False),
                              ("功率没有列明，另有 5W。",False)):
            self.assertEqual(grade(missing,{**example,"answer":answer},CAT,CALLS[:1])["passed"],passed)

    def test_pair_savings_only_common_passes(self):
        def rows(*xs):
            return [dict(passed=ok,positive=True,total_ms=dt,first_visible_ms=dt) for ok,dt in xs]
        report=summarize({"old":rows((True,90),(False,20),(True,200)),
                          "new":rows((True,60),(True,80),(False,5))})
        self.assertEqual([report["new"][k] for k in ("gains","losses","common_pass","paired_saving_ms")],
                         [1,1,1,30])

    def test_dense_sparse(self):
        docs=[({"pk":1},[.1,1],{1:1}),({"pk":2},[1,.1],{2:1})]
        self.assertEqual(ranked(docs,[0,1],{2:1},(1,1),(.8,.2),1)[0]["entity"]["pk"],1)
        self.assertEqual(ranked(docs,[0,1],{2:1},(1,1),(.2,.8),1)[0]["entity"]["pk"],2)


class Safety(IsolatedAsyncioTestCase):
    async def test_no_blind_backup_or_web_or_ablation(self):
        for backend,web,ablate in (("backup",False,False),("milvus",True,False),("milvus",False,True)):
            with self.assertRaises(ValueError):
                await run("blind",backend,web,ablate)

    async def test_setup_state_does_not_cross_arms(self):
        from app.query_process.manual_metrics import current
        from app.query_process.agent.nodes.node_search_embedding import search_observer
        sessions=[]
        async def ask(state,context):
            self.assertFalse(context.allow_web_search)
            self.assertFalse(context.history_store.configured)
            if state["original_query"]=="上一轮":
                self.assertFalse(state["chat_history"])
                self.assertFalse(state["dialogue_state"])
                sessions.append(state["session_id"])
            else:
                self.assertEqual(state["session_id"],sessions[-1])
                self.assertEqual(len(state["chat_history"]),2)
                self.assertEqual(state["dialogue_state"],{"confirmed":True})
                for d,n in CALLS:
                    search_observer.get()(d,n,"")
                current.get().values["first_visible_ms"]=42
            await context.emit("delta",{"text":OUTPUT["answer"]})
            return {**OUTPUT,"dialogue_state":{"confirmed":True}}
        graph=AsyncMock()
        graph.ainvoke.side_effect=ask
        for profile in ("p32-combined","p33-combined"):
            scored=await measure(graph,profile,{**QUESTION,"setup":["上一轮"]},CAT,False)
            self.assertTrue(scored["passed"])
        self.assertEqual(len(set(sessions)),2)

    async def test_reject_invalid_stream(self):
        graph=AsyncMock()
        graph.ainvoke.return_value=OUTPUT
        trial=Customer(None,dict(scope="fake"),"p33-combined",False)
        with self.assertRaises(RuntimeError):
            await trial.request(graph,"合成消息",False)


if __name__=="__main__":
    main()
