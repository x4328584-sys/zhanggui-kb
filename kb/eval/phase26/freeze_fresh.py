"""独立留出集。旧密封文件只用于机器校验及排除已用主体，禁止打印单题。"""
import asyncio
import re
from kb.eval.phase25.common import (Catalog, PRIVATE, MANIFEST, LAB, save, get, targets,
    require, match_evidence, fingerprint, source_key, execute, log, developer_cases)
from kb.eval.phase25.freeze import build_piece

FRESH=LAB.parent/"phase26_fresh_v3"
QUESTIONS=FRESH/".sealed"/"cases.json"
LOCK=FRESH/"manifest.json"
MISSING=(
    ("官方建议的二手回收价是多少？",r"二手|回收价|折旧|估价|换购"),
    ("有附送延长保修服务的兑换码吗？",r"延保|延长保修|兑换码|激活码|保修卡"),
    ("厂家给出了外包装油墨的具体成分吗？",r"油墨|印刷材料|颜料"),
    ("纸质手册每本用了多少克纸？",r"用纸|纸张重量|纸张克重|纸重|纸的重量"),
    ("厂家给出了这款产品生产线的年产能吗？",r"年产|产能|生产线"),
    ("厂家推荐的购买分期利率是多少？",r"分期|利率|贷款|月供"),
)


async def build():
    require(not QUESTIONS.exists() and not LOCK.exists(),"已有独立留出集")
    cat=Catalog()
    old=get(PRIVATE)
    require(fingerprint(old)==get(MANIFEST)["holdout"],"旧留出集校验失败")
    excluded=targets(developer_cases())|targets(old)
    del old
    with cat.reg.search_filter() as active:
        files=cat.client.query(cat.coll,filter=active,output_fields=["item_name","file_title"],
                               limit=16384,consistency_level="Strong",timeout=20)
    require(len(files)<16384,"文件清单截断")
    used_titles={r["file_title"] for r in files if r["item_name"] in excluded}
    overlap={r["item_name"] for r in files if r["file_title"] in used_titles}
    names=sorted(set(cat.versions)-excluded-overlap,key=fingerprint)
    require(len(names)==8,"可用新商品数量变化")
    pool={n:cat.fetch("item_name",[n]) for n in names}
    sem=asyncio.Semaphore(3)
    async def pieces(n):
        candidates=pool[n]
        out=[]
        for _ in range(2):
            piece=await build_piece(n,candidates,sem)
            require(piece and piece["question"] not in {v["question"] for v in out},"独立引文不足")
            out.append(piece)
            candidates=[r for r in candidates if source_key(r)!=source_key(piece["ref"])
                        and piece["ref"]["quote"] not in r["content"]]
        return out
    log("独立验证开始，排除旧商品及重叠手册，新商品数",len(names))
    items=dict(zip(names,await asyncio.gather(*(pieces(n) for n in names))))
    cases=[]
    def add(question,products,refs):
        cases.append(dict(id=f"F{len(cases)+1:02}",split="holdout_v3",question=question,
                          item_names=products,evidence=refs))
    for i,n in enumerate(names):
        for part in items[n][:1 if i<4 else 2]:
            add(n+" "+part["question"],[n],[part["ref"]])
    for i in (0,2):
        pair=names[i:i+2]
        add("请分别核对两种产品的说明书。"+" ".join(n+" "+items[n][1]["question"] for n in pair),
            pair,[items[n][1]["ref"] for n in pair])
    negatives=set()
    for q,pattern in MISSING:
        choices=[n for n in names if n not in negatives and all(not re.search(pattern,
                    re.sub(r"\s+","",r["content"])) for r in pool[n])]
        if choices:
            n=choices[0]
            add(n+" "+q,[n],[])
            negatives.add(n)
        if len(negatives)==4:
            break
    require(len(cases)==18 and len({r["question"] for r in cases})==18 and
            not targets(cases)&excluded,"留出集隔离失败")
    require(match_evidence(cases,[r for v in pool.values() for r in v])==16,"引文不独立")
    cat.check()
    save(QUESTIONS,cases)
    save(LOCK,dict(digest=fingerprint(cases),versions=fingerprint(cat.versions),products=len(names),
                   positive=14,negative=4,multi=2,profiles=["baseline","p25-subject","p26-subject"]))
    log("独立集已密封",len(cases),LOCK)


if __name__=="__main__":
    execute(lambda:asyncio.run(build()))
