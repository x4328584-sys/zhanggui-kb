"""固定一次 CPU 实际检索结果，复核调试集按键对比题的文本、原文与引用编号。"""
import asyncio
from datetime import datetime
import re
from app.query_process.agent.nodes.node_answer_output import build_answer_prompt, ownership_note, generate_answer
from kb.eval.phase25.common import Catalog, execute, log, require, save
from kb.eval.phase25.runtime import device_setup
from kb.query_process.main_graph import build_query_graph
from .customer_cases import CASES, REF, ROOT, verify
from .customer_trial import Customer, audit, use_query_profile


def check(result, case, note):
    body = result["answer"].removeprefix(note)
    docs = result["context_chunks"]
    sides = []
    for key in case.refs:
        name, quote = REF[key]
        indices = [i for i,d in enumerate(docs,1) if d.get("item_name")==name
                   and quote in re.sub(r"[\s*]","",d["text"])]
        sides.append(dict(evidence=indices, named=name.split()[-1] in body,
                          cites_quote=any(f"[{i}]" in body for i in indices)))
    return dict(sides=sides, long_press="长按" in body, repeated=bool(re.search("连续|多次|反复",body)),
                owns_first=result["answer"].startswith(note) and bool(note),
                marker_in_body=bool(re.search(r"\[M\d+\]",body)))


async def main():
    device_setup("cpu")
    cat = Catalog()
    verify(cat)
    case = next(c for c in CASES if c.code=="X03")
    graph = build_query_graph()
    with use_query_profile("p26-subject"):
        result = await Customer(case).ask(graph,case.question)
        docs = result["context_chunks"]
        require(set(result["item_names"])==case.targets and docs,"目标未就绪")
        note = ownership_note(result)
        prompt = build_answer_prompt(result,docs)
        async def one(index):
            if index:
                body = await generate_answer(prompt,is_stream=False)
                r = {**result,"answer":note+body}
            else:
                r = result
            checks = check(r,case,note)
            checks["grade"] = await audit(case,r)
            checks["without_note"] = await audit(case,{**r,"answer":r["answer"].removeprefix(note)})
            return checks
        rows = await asyncio.gather(*(one(i) for i in range(4)))
    cat.check()
    path = ROOT/("pair_probe_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    save(path,dict(device="cpu",code=case.code,rows=rows))
    log("对比复核完成",len(rows),path.name)


if __name__=="__main__":
    execute(lambda:asyncio.run(main()))
