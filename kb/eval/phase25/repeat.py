"""只在旧无答案题上复测生成拒答稳定性。沿用固定的证据和第二版同一评分标准。"""
import asyncio
from types import SimpleNamespace
from app.query_process.agent.nodes.node_answer_output import node_answer_output
from app.query_process.tuning import use_query_profile
from kb.query_process.context import QueryContext
from .answers import references, sources, judge
from .common import Catalog, developer_cases, source_key, LAB, log, save, execute, require


async def run():
    cases = [c for c in developer_cases() if not c["evidence"]]
    cat = Catalog()
    refs, old = references()
    prompts = {}
    arm = "p25-no-units"
    picked = {c["id"]:sources(c,arm,refs,old) for c in cases}
    docs = cat.documents({source_key(e) for rows in picked.values() for e in rows},["file_title"])
    for c in cases:
        candidates = []
        for ref in picked[c["id"]]:
            r = docs[source_key(ref)]
            candidates.append(dict(r,source_type="milvus",source="local",text=r["content"],title=r["file_title"],
                                   evidence_id="milvus:"+str(r["pk"])))
        require(candidates, "复测必须有非空候选")
        prompts[c["id"]] = dict(original_query=c["question"], rewritten_query=c["question"],
                                item_names=c["item_names"],chat_history=[],reranked_docs=candidates,is_stream=False)
    sem = asyncio.Semaphore(2)
    async def trial(c,name,i):
        runtime = SimpleNamespace(context=QueryContext(defer_answer_persistence=True,allow_web_search=False))
        async with sem:
            with use_query_profile(name):
                result = await node_answer_output(prompts[c["id"]],runtime)
            flags = await judge(c,result)
            return dict(id=c["id"],round=i,profile=name,**flags)
    records = []
    for i in range(3):
        records.extend(await asyncio.gather(*(trial(c,name,i) for c in cases
                        for name in ("p25-no-units","p25-support"))))
        log("重复测量",i+1,"/ 3")
    cat.check()
    save(LAB/"repeat.json",records)
    for name in ("p25-no-units","p25-support"):
        rows = [v for v in records if v["profile"]==name]
        log(name,len(rows),"正确拒答",sum(v["abstain"] and not v["unsupported"] for v in rows),
            "明确提及缺失",sum(v["mentions_gap"] for v in rows),"无依据",sum(v["unsupported"] for v in rows))


if __name__=="__main__":
    execute(lambda:asyncio.run(run()))
