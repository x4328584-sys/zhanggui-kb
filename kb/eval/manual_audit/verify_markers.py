"""Supplemental deterministic audit of a second generation. Store only marker and assertion outcomes."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unicodedata

from kb.eval.manual_audit.catalog import active, execute, info
from kb.eval.manual_audit.validation import BASE, LOCK, NEW, load_suite, pack
from kb.eval.manual_audit.validate_answers import restore

# Positive controls. These are coverage indicators, not semantic entailment checks.
CHECKS = {
    "T1": ["1500|一千五", "3000|三千"],
    "T2": ["释放","ip","pppoe","dhcp","ppp(?!oe)"],
    "T3": ["不亮|熄灭|关闭","绿","蓝"],
    "T4": ["打印信息报告","pcl","ps"],
    "T5": ["向屏幕前|向前|朝前|朝屏幕|面向屏幕.*前"],
    "T6": ["正在处理|处理中|已经在处理|已进入|已开始|已在处理|继续打印|打印几页|需要.*时间"],
    "S1": ["使用数据|使用信息|使用情况","会员中心"],
    "S2": ["确定","开始键|开始按键|开始按钮"],
    "S3": ["空格","返回"],
    "S4": ["人像|头像|肖像","水印"],
    "S5": ["任务栏","是|确认"],
    "H1": ["保存方式|保存格式|选择.*保存"],
    "H2": ["悬浮球","打印"],
    "C1": ["nat|地址转换"],
    "C2": ["冷色|偏冷","中性"],
    "C3": ["绿","1分钟|一分钟|60秒|六十秒"],
}
GAP = re.compile(r"未.{0,12}(?:提|给|说|标|知|明|记|列|载|披露|提供)|没有|无法|不足|不确定|不能确定|缺少|没提供|没写|无相关|无从")
NEGATIVE_VALUE = {"U1":r"\d+(?:个|颗|粒)","U2":r"\d+(?:\.\d+)?(?:wh|瓦时|瓦特小时)",
                  "U3":r"\d+月\d+[日号]","U4":r"\d+(?:\.\d+)?(?:微米|μm)"}


def assess(case, result):
    docs = result["context_chunks"]
    text = unicodedata.normalize("NFKC",result["answer"]).lower()
    markers = set(map(int,re.findall(r"\[(\d+)\]",text)))
    text = re.sub(r"\[\d+\]|\s+|,|\*","",text)
    valid = bool(markers) and all(1<=i<=len(docs) for i in markers)
    cited = {docs[i-1]["source_chunk_id"] for i in markers if 1<=i<=len(docs)}
    required = {g["chunk"] for g in case["gold"]}
    out = dict(valid_numbers=valid, count=len(markers), gap=bool(GAP.search(text)))
    code = case["id"]
    if required:
        out["all_sources_cited"] = valid and required<=cited
        out["key_phrases"] = all(re.search(pattern,text) for pattern in CHECKS[code])
        out["strict"] = out["all_sources_cited"] and out["key_phrases"]
    else:
        out["gap_without_value"] = out["gap"] and not re.search(NEGATIVE_VALUE[code],text)
    return out


async def run(audit,out):
    os.environ["ANSWER_LLM_TEMPERATURE"]="0"
    from kb.milvus_client import milvus_client
    from app.query_process.tuning import use_query_profile
    from app.query_process.agent.nodes.node_answer_output import node_answer_output
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from kb.query_process.context import QueryContext
    before,cases,catalog = load_suite(audit)
    collection = load_search_settings().milvus_chunk_collection
    ctx = QueryContext(history_store=None,defer_answer_persistence=True,allow_web_search=False)
    data = {"seal":LOCK,"results":[]}
    async def trial(case, profile, row):
        source = catalog[case["version"]]
        docs = restore(row["kept"],source,profile,collection)
        state = dict(original_query=case["query"],rewritten_query=case["query"],item_names=[case["item"]],
                     chat_history=[],reranked_docs=docs,is_stream=False)
        with use_query_profile(profile):
            result = await node_answer_output(state,SimpleNamespace(context=ctx))
        observed = pack(result["context_chunks"],case,source)
        if result["history_assistant_saved"] or any(row[k]!=v for k,v in observed.items()):
            raise RuntimeError("evidence changed")
        return assess(case,result)
    try:
        for i,case in enumerate(cases):
            for _ in range(60):
                source = json.loads((out/"independent.json").read_text(encoding="utf8"))
                if len(source["results"])>i and (i<len(cases)-1 or source["verified"]):
                    break
                await asyncio.sleep(2)
            row=source["results"][i]
            if source["seal"]!=LOCK or row["id"]!=case["id"]:
                raise ValueError("wrong source")
            pair = await asyncio.gather(*(trial(case,p,row[p]) for p in (BASE,NEW)))
            data["results"].append(dict(id=case["id"],**dict(zip((BASE,NEW),pair))))
            if (i+1)%4==0:
                info(f"marker verification completed={i+1}/{len(cases)}")
        if active()!=before:
            raise RuntimeError("version drift")
        (out/"markers.json").write_text(json.dumps(data,indent=2),encoding="utf8")
    finally:
        milvus_client.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--audit",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    asyncio.run(run(args.audit,args.output))


if __name__=="__main__":
    execute(main)
