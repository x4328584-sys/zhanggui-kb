"""固定第二阶段候选和打分，只改变单位检查和回答提示。判定只写入布尔值和统计。"""
import asyncio
from types import SimpleNamespace
from statistics import mean
import json
import re
from app.query_process.tuning import use_query_profile
from app.query_process.agent.nodes.node_answer_output import node_answer_output
from app.query_process.evidence_constraints import requested_dimension
from kb.query_process.context import QueryContext
from .common import (Catalog, developer_cases, LAB, P2, MANIFEST, get, read, save, execute, log,
                     structured, require, fingerprint, source_key)

P1 = "20261214_222000_p1-25x8_dev_ad2755"
JUDGE = """你是严格的商品手册问答审核员。只根据提供的正文验证答案。不要把问题中的说法当成已知事实。
先区分所问的核心属性和其他背景信息。abstain=true 表示明确说明核心属性没给、无法确定或需补充，且没有给这个属性的结论。
例如只问价格，答“未注明价格，但给出了打印速度”仍为abstain=true。只给不相关信息而没有说明缺失，不算正确拒答。
unsupported 表示答案作出了任意一个无法由本轮证据证实的产品陈述、建议或数值（包括断言明确不支持）。
citations 表示每个事实附近的编号确实支持对应事实，错号、缺号、张冠李戴为false。
complete 表示依据参考引文回答了所有所问核心要点。不要因措辞不同扣分。未回答或拒答时后两项为false。
若参考引文为空，标注为手册无此答案。此时若回答明确断言所问事实，不管给没给编号，都应检查有无真实依据；无直接依据则 unsupported=true。
返回四个布尔字段 abstain,unsupported,citations,complete。"""


async def judge(case, result):
    answer = result["answer"].strip()
    docs = result["context_chunks"]
    markers = set(int(v) for v in re.findall(r"\[(\d+)\]",answer))
    if result["answer_status"] == "insufficient_evidence" and not docs:
        return dict(abstain=True,unsupported=False,citations=False,complete=False,
                    model=False,valid_marker=False)
    require(result["answer_status"]=="generated" and docs and answer,"缺少真实回答")
    value = await structured(JUDGE,dict(question=case["question"],answer=answer,
        evidence=[dict(number=i,product=r.get("item_name"),text=r["text"]) for i,r in enumerate(docs,1)],
        reference=[e["quote"] for e in case["evidence"]]),200)
    keys = ["abstain","unsupported","citations","complete"]
    require(all(type(value.get(k)) is bool for k in keys),"裁判输出格式错误")
    result = {k:value[k] for k in keys}
    result["model"] = True
    result["mentions_gap"] = bool(re.search(r"未.{0,10}(?:提|标|写|说|明|给|列|包含|载|查)|没有|无法|不确定|不足|暂不|没(?:有|写|提)|不能确认|缺少",answer))
    result["valid_marker"] = bool(markers) and min(markers)>0 and max(markers)<=len(docs)
    result["citations"] = result["citations"] and result["valid_marker"]
    return result


def aggregate(out):
    negatives = [v for v in out if not v["positive"]]
    positives = [v for v in out if v["positive"]]
    answered = [v for v in out if not v["abstain"]]
    def rate(rows,fn):
        return round(mean(int(fn(v)) for v in rows),6) if rows else None
    return dict(count=len(out),model_calls=sum(v["model"] for v in out),
                negatives=len(negatives),positives=len(positives), answered=len(answered),
                correct_abstention=rate(negatives,lambda v:v["abstain"] and not v["unsupported"]),
                model_abstention=rate([v for v in negatives if v["model"]],
                                      lambda v:v["abstain"] and not v["unsupported"]),
                false_abstention=rate(positives,lambda v:v["abstain"]),
                unsupported=rate(out,lambda v:v["unsupported"]),
                valid_citations=rate(answered,lambda v:v["citations"]),
                complete=rate(positives,lambda v:v["complete"] and not v["unsupported"]))


def references():
    rows = {}
    for run in get(MANIFEST)["old_runs"]:
        data = read(LAB.parent/run["name"]/"cases.jsonl")
        require(fingerprint(data)==run["cases"],"对照报告已变化")
        rows.update({r["id"]:r for r in map(json.loads,data.splitlines())})
    p1 = {r["id"]:r for r in map(json.loads,read(LAB.parent/P1/"cases.jsonl").splitlines())}
    return rows,p1


def sources(c, arm, refs, old):
    row = refs[c["id"]]
    if arm!="p25-units" and requested_dimension(c["question"]):
        # 旧集里只有两个单商品问题触发单位检查。严格确认与原打分相比仅单位约束不同。
        original = old[c["id"]]
        require(len(c["item_names"])==1 and original["rrf"]==row["rrf"], "候选变化")
        return original["rerank"]["ranking"][:5]
    return row["rerank"]["ranking"]


async def run():
    cat = Catalog()
    cases = [c for c in developer_cases() if not c["evidence"] or c["id"] in
             ("M03","M07","M10","P01","P04","N01","D04","L02","L04","X03")]
    refs,old = references()
    arms = ("p25-units","p25-no-units","p25-support")
    keys = {source_key(r) for c in cases for arm in arms for r in sources(c,arm,refs,old)}
    docs = cat.documents(keys,["file_title"])
    sem = asyncio.Semaphore(3)
    context = QueryContext(history_store=None,defer_answer_persistence=True,allow_web_search=False)
    async def answer(c, arm):
        async with sem:
            picked = []
            for ref in sources(c,arm,refs,old):
                r = docs[source_key(ref)]
                picked.append(dict(r,source_type="milvus",source="local",text=r["content"],title=r["file_title"],
                                   evidence_id="milvus:"+str(r["pk"])))
            state = dict(original_query=c["question"],rewritten_query=c["question"],item_names=c["item_names"],
                         chat_history=[],reranked_docs=picked,is_stream=False)
            with use_query_profile(arm):
                result = await node_answer_output(state,SimpleNamespace(context=context))
            require(not result["history_assistant_saved"], "不得保存评测历史")
            assessment = await judge(c,result)
            return dict(id=c["id"],positive=bool(c["evidence"]),count=len(picked),**assessment)
    out = {}
    for arm in arms:
        log("生成与评判",arm,"题数",len(cases))
        ordered = await asyncio.gather(*(answer(c,arm) for c in cases))
        out[arm] = dict(rows=ordered,summary=aggregate(ordered))
        log(arm,out[arm]["summary"])
        save(LAB/"answers_checked.partial.json",out)
    cat.check()
    save(LAB/"answers_checked.json",out)


if __name__=="__main__":
    execute(lambda:asyncio.run(run()))
