"""人工标注的场景与边界回归，不请求远端服务。"""
import hashlib
import re
import unittest
from unittest.mock import patch

from app.recommendation import cards, catalog
from app.recommendation.requirements import request, requirements, target
from app.tool.catalog_specs import SPECS

ALL = cards.load_cards()


def memory(text, ident="m", category="buying_pref"):
    return dict(text=text,id=ident,category=category)


def turn(text,facts=(),history=()):
    mode = request(text,history)
    assert mode
    with patch.object(catalog,"verified_cards",side_effect=lambda rows,n: rows[:n]):
        return catalog.reply(text,facts,mode,history)


class Catalog(unittest.TestCase):
    def test_inventory(self):
        self.assertEqual({c["name"] for c in ALL},set(SPECS))
        for card in ALL:
            category, specs = SPECS[card["name"]]
            self.assertEqual(card["category"],category)
            self.assertEqual([(s["features"],s["label"]) for s in card["specs"]],
                             [(tags.split(),label) for _,tags,label in specs])
            self.assertTrue(all(len(s["sha256"])==64 and s["pk"] and s["chunk"] for s in card["specs"]))

    def test_routes(self):
        for q in ["想买一台可以接 HDMI 的显示器","我想要支持分屏的平板","给我挑一台办公笔记本","需要两路宽带的路由器"]:
            self.assertEqual(request(q,[]),target(q))
        for q in ["我刚买了台路由器","只帮我记住我想要支持分屏的平板","忘记显示器预算",
                  "我那台笔记本和 B3-510 相比哪个好","请推荐一台 B3-241H 显示器的配件",
                  "两台显示器有什么区别","推荐我在用的显示器怎么安装","我不想买平板","平板需要安装什么吗",
                  "我家那台显示器怎么打开护眼模式","你还记得我想要什么显示器吗","我在用的那台电脑"]:
            self.assertFalse(request(q,[]),q)
        self.assertEqual(target("给笔记本外接一台显示器"),"显示器")
        self.assertEqual(target("需要能外接显示器的笔记本"),"笔记本")
        self.assertEqual(target("一次采购笔记本和路由器"),"multiple")
        last = [{"role":"assistant","content":"你想选哪类产品？"}]
        self.assertEqual(request("打印机",last),"printer")
        self.assertEqual(request("显示器",last),"显示器")
        self.assertFalse(request("显示器是不是可以调高度？",[]))

    def test_manual_scenarios(self):
        for question, candidates in [
            ("推荐带 DP 和 VGA 以及 HDMI 的显示器",{"华为擎云 M272Q","华为显示器 B3-241H"}),
            ("推荐支持VGA和75Hz的显示器",{"华为显示器 B3-211H"}),
            ("推荐可以给笔记本供电的显示器",{"华为显示器 B7-281U"}),
            ("推荐支持 USB-C 供电的显示器",{"华为显示器 B7-281U"}),
            ("帮我选有网口、人脸登录的笔记本",{"华为擎云 L420x","华为擎云 L540x"}),
            ("推荐有DP和串口的台式机",{"华为擎云 B530","华为擎云 B730"}),
            ("推荐有电子书模式且能投屏的平板",{"华为平板C5"}),
            ("推荐带无线、QoS、VPN的路由器",{"H3C NER214W 路由器"}),
            ("推荐双WAN和负载均衡的路由器",{"H3C NR-1200W"}),
            ("推荐可以用4G联网的网关",{"H3C LA2608 室内无线网关"})]:
            a,used,refs,names = turn(question)
            self.assertEqual(set(names),candidates,question)
            self.assertFalse(used)
            self.assertTrue(refs)
            self.assertEqual(set(range(1,len(refs)+1)),set(map(int,re.findall(r"\[(\d+)\]",a))))
            self.assertEqual(len(refs),len({r["evidence_id"] for r in refs}))

    def test_limits(self):
        for q in ("推荐一款显示器，必须4K和HDMI","推荐一台带独显的轻薄笔记本","推荐一款戴尔显示器要HDMI",
                  "推荐一台同时有VGA和USB-C的显示器","推荐带WiFi 7的路由器，必须支持"):
            self.assertEqual(turn(q)[2:],([],[]),q)
        msg,_,_,names = turn("推荐4K显示器，HDMI，预算3000元")
        self.assertIn("分辨率缺少",msg)
        self.assertIn("不能确认是否在预算内",msg)
        self.assertNotIn("华为显示器 B3-211H",names)
        self.assertNotIn("华为显示器 B3-243H",names)
        self.assertNotIn("budget",requirements("重量不超过1.5kg的笔记本","笔记本",[]))
        self.assertIn("仅 HSN-CBA", turn("推荐无线投屏的显示器")[0])
        self.assertIn("共用同一份手册", turn("推荐双HDMI的台式机")[0])

    def test_memory_priority(self):
        facts=[memory("我希望显示器有HDMI和升降功能"),memory("显示器预算2000元","a"),
               memory("打印机预算3000元","b"), memory("DP接口损坏","c","service_note")]
        msg,used,refs,names = turn("推荐显示器，预算2500元",facts)
        self.assertEqual([r["id"] for r in used],["m"])
        self.assertIn("[M1]",msg)
        self.assertIn("2,500",msg)
        self.assertNotIn("3,000",msg)
        self.assertTrue(names and refs)
        self.assertNotIn("budget",requirements("推荐显示器","显示器",facts+[memory("显示器预算8000元","d")]))
        self.assertIn("哪类产品",turn("所以有什么推荐",facts)[0])
        self.assertFalse(turn("只看VGA的显示器，推荐一下",facts)[1])
        self.assertFalse(turn("推荐一款手写平板",facts)[1])

    def test_immediate_followup(self):
        history=[dict(role="user",content="想买一台显示器，预算1800元"),dict(role="assistant",content=turn("推荐显示器")[0])]
        msg,_,_,names = turn("HDMI 和 DP，能升降",[],history)
        self.assertIn("1,800",msg)
        self.assertEqual(names,["华为显示器 B3-271Q","华为显示器 B5-341W"])
        history += [dict(role="user",content="HDMI 和 DP，能升降"),dict(role="assistant",content=msg)]
        self.assertEqual(turn("所以有什么推荐",[],history)[-1],names)

    def test_recheck_after_ranking(self):
        # 让第一名因五种不同的故障失效。首批只查两款，再按原顺序递补第三名。
        ordered = catalog.rank(ALL,"显示器",{"hdmi":True})
        def row(c,s):
            text = "fixture"+str(s["pk"])
            s["sha256"] = hashlib.sha256(text.encode()).hexdigest()
            return dict(pk=s["pk"],item_name=c["name"],file_title=s["title"],content=text,
                        source_chunk_id=s["chunk"],metadata={"import_version":c["version"]})
        from copy import deepcopy
        for key,value in (("content","changed"),("metadata",{"import_version":"old"}),("file_title","other"),
                          ("source_chunk_id","other"),("item_name","other")):
            sample = deepcopy(ordered[:4])
            hits = list({s["pk"]:row(c,s) for c in sample for s in c["specs"]}.values())
            hits[0][key] = value
            requests = []
            def read(ids):
                requests.append(set(ids))
                return [r for r in hits if r["pk"] in ids]
            self.assertEqual(cards.verified_cards(sample,2,read=read),sample[1:3])
            self.assertEqual(len(requests),2)
            self.assertEqual(requests[0],{s["pk"] for c in sample[:2] for s in c["specs"]})
        with patch.object(cards,"fetch",side_effect=TimeoutError()):
            result = catalog.reply("推荐一台 HDMI 显示器",[],"显示器")
            self.assertFalse(result[2] or result[3])


if __name__=="__main__":
    unittest.main()
