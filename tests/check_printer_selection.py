"""离线选购回归。当前已核验卡片是固定输入，打桩隔离网络。"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import mongomock
from app.customer_memory.facts import candidates
from app.customer_memory.store import Store
from app.customer_memory.turn import handle
from app.recommendation import printers as p


SAMPLE = "我们办公室有20人，每月打印3000页，我想要支持双面打印的打印机，打印机预算3000元"
CARDS = json.loads(p.INDEX.read_text(encoding="utf8"))["cards"]


def fact(text, key="budget", category="buying_pref"):
    return {"text":text,"id":key,"category":category}


class Selection(unittest.IsolatedAsyncioTestCase):
    def test_routing(self):
        for text in (SAMPLE,"推荐一款打印机","帮我选一款支持双面的打印机","想买A4黑白打印机","需要带无线功能的打印机"):
            self.assertEqual(p.request(text,[]),"printer",text)
        for text in ("我刚买了华为显示器 B3-241H","打印机双面打印需要设置吗","CS2610DNW打印机怎么设置双面打印",
                     "请推荐一盒打印机墨盒","我想要打印机，只记录，别推荐","我在用的打印机怎么换纸",
                     "我想要支持无线的打印机和某台电脑对比","打印机预算改为5000","我们办公室有20人","我不想买打印机"):
            self.assertFalse(p.request(text,[]),text)
        self.assertEqual(p.request("根据我的需求，推荐几款合适的",[]),"previous")
        self.assertIsNone(p.reply("给我推荐一下",[fact("电脑预算3000元")],"previous"))

    def test_fields(self):
        self.assertEqual({k:v.value for k,v in p.needs(SAMPLE,[]).items()},
                         {"people":20,"volume":(3000,"页"),"budget":3000,"auto":True})
        self.assertEqual(len(candidates(SAMPLE)),4)
        self.assertEqual(candidates("请只帮我记住我想要支持双面打印的打印机"),["我想要支持双面打印的打印机"])
        self.assertNotIn("budget",p.conditions("每月打印3000页"))
        self.assertEqual(p.conditions("打印机3000元以内")["budget"].value,3000)
        self.assertEqual(p.conditions("月印量1.5万页")["volume"].value,(15000,"页"))

    def test_contextual_follow_up(self):
        for question in ("所以有什么推荐","所以，有什么推荐吗？","那有什么推荐的","有啥推荐的没",
                         "有没有合适的推荐一下","那么你会推荐哪款","所以你觉得哪款更合适？",
                         "所以 给我推荐一下吧","所以有什么相关推荐？","所以，哪款比较适合我？"):
            self.assertEqual(p.request(question,[]),"previous",question)
        for question in ("所以有什么推荐的耳机","有什么推荐的书","所以有什么推荐的安装方法",
                         "不需要推荐了","你推荐的型号有什么区别","别推荐","选第2款","取消"):
            self.assertFalse(p.request(question,[]),question)
        for topic in ("我需要一台显示器","帮我买个路由器","我需要一台电脑"):
            self.assertFalse(p.request("所以有什么推荐",[{"role":"user","content":topic}]))

    async def test_retry_after_wrong_clarification(self):
        store=Store(mongomock.MongoClient().db.history)
        memory=SimpleNamespace(store=store,engine=SimpleNamespace(recall=AsyncMock(return_value=[])))
        question="所以有什么推荐"
        snapshot={"version":2,"revision":2,"last_task_id":"t1","confirmed_entities":[],
                  "last_intent":"product_query","pending":{"pending_type":"product","question":question,
                  "requested_slot":"item_names","candidates":[],"item_names":[],
                  "confirmed_entities":[],"clarification_round":1}}
        history=[{"role":"user","content":SAMPLE},{"role":"assistant","content":"已记录。"},
                 {"role":"user","content":question},{"role":"assistant","content":"请补充准确的商品名称或型号。"}]
        state={"memory_scope":"e"*64,"task_id":"t2","original_question":question,
               "chat_history":history,"dialogue_state":snapshot}
        with patch.object(p,"verified_cards",return_value=CARDS):
            result=await handle(state,memory,AsyncMock(side_effect=AssertionError("不能再次追问型号")))
            self.assertEqual(result["item_names"],["LJ2680DN","CS2610DNW"])
            self.assertEqual(len(result["answer_citations"]),4)
            self.assertIsNone(result["dialogue_state"]["pending"])
            self.assertFalse(result["memory_extract"])
            self.assertEqual(snapshot["pending"]["requested_slot"],"item_names")
            blank=await handle({**state,"chat_history":[],"dialogue_state":{}},memory,AsyncMock(
                side_effect=AssertionError("未知品类不索要型号")))
            self.assertFalse(blank["item_names"])
            self.assertIn("哪类产品",blank["answer"])

    def test_memory(self):
        current=fact("打印机预算5000元")
        old=fact("电脑预算6000元","pc")
        generic=fact("预算7000元","general")
        self.assertEqual(p.needs("推荐打印机",[current,old,generic])["budget"].value,5000)
        self.assertEqual(p.needs(SAMPLE,[current,old,generic])["budget"].value,3000)
        self.assertNotIn("budget",p.needs("推荐打印机",[old]))
        self.assertNotIn("budget",p.needs("推荐打印机",[current,fact("打印机预算8000元")]))
        self.assertNotIn("wifi",p.needs("推荐打印机",[fact("我想要无线耳机")]))
        self.assertNotIn("auto",p.needs("推荐打印机",[fact("打印机双面打印卡纸","q","service_note")]))

    def test_selection(self):
        result=p.rank(CARDS,{"volume":(3000,"页"),"people":20,"auto":True})
        self.assertEqual([r[1] for r in result[:2]],["LJ2680DN","CS2610DNW"])
        self.assertNotIn("GC251 DNS",[r[1] for r in p.rank(CARDS,{"volume":(3000,"张")})])
        self.assertFalse(p.rank(CARDS,{"a3":True}))
        self.assertFalse(p.rank(CARDS,{"wifi":True,"brand":"佳能"}))
        self.assertEqual(p.rank(CARDS,{"color":True,"wifi":True,"auto":True})[0][1],"CS2610DNW")
        self.assertNotIn("CS2610DNW",[r[1] for r in p.rank(CARDS,{"laser":True})])
        self.assertNotIn("LJ2268/LJ2268W",[r[1] for r in p.rank(CARDS,{"auto":True})])

    def test_stale_cards(self):
        card=CARDS[0]
        with patch.object(p,"fetch",return_value=[]):
            self.assertEqual(p.verified_cards(),[])
        rows=[dict(pk=s["pk"],item_name=card["name"],file_title=s["title"],source_chunk_id=s["chunk"],
                   metadata={"import_version":card["version"]},content="内容已变化") for s in card["specs"]]
        with patch.object(p,"fetch",return_value=rows):
            self.assertEqual(p.verified_cards(),[])

    async def test_direct(self):
        store=Store(mongomock.MongoClient().db.history)
        memory=SimpleNamespace(store=store,engine=SimpleNamespace(recall=AsyncMock(return_value=[])))
        async def turn(text):
            return await handle({"memory_scope":"e"*64,"task_id":"t","original_question":text},
                                memory,AsyncMock(side_effect=AssertionError("不应进入普通模型")))
        with patch.object(p,"verified_cards",return_value=CARDS):
            result=await turn(SAMPLE)
            self.assertTrue(result["memory_extract"])
            self.assertEqual(len(result["answer_citations"]),4)
            self.assertIn("不能确认",result["answer"])
            self.assertNotIn("后台整理",result["answer"])
            note=await turn("只帮我记住我想要支持双面打印的打印机，不用推荐")
            self.assertTrue(note["memory_extract"])
            self.assertFalse(note["item_names"])
            self.assertIn("只记录",note["answer"])
            broad=await turn("推荐个打印机")
            self.assertFalse(broad["item_names"])
            self.assertIn("彩色",broad["answer"])
        with patch.object(p,"verified_cards",side_effect=TimeoutError):
            fail=await turn(SAMPLE)
            self.assertFalse(fail["answer_citations"])
            self.assertTrue(fail["memory_extract"])


if __name__=="__main__":
    unittest.main()
