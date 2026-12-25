"""回放 P27 冻结池。默认只重放真实 CPU 探针的三位小数，--cpu 可选重新评分。"""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb.eval.manual_audit.catalog import execute, info
from kb.eval.manual_audit.validation import load_suite, NEW, LOCK, pack
from kb.eval.manual_audit.validate_answers import restore

D = ROOT/"outputs/retrieval_eval"
DEST = D/"p28_rerank_20261219"
PROFILE = "p28-retrieval"
POOL_SHA = "1e5c2477739f61abace975fac3e669ec0a4c8d5b0b0fa75c4f99620a83c2d887"
# 2026-12-19 仅供回放。向量顺序为 P27 单路冻结池。key 的布尔值标记是否带商品名前缀。
# 第二项是窗口与原文的较高分，第三项为明示章节副本的得分。无给定文本或具体商品名。
MEASURED = {
    ("T6",True): ([.617,.728,.168,.631,.006,.081,.102,.751],{2:.178},{}),
    ("T6",False): ([.376,.016,.334,.006,.001,.012,.032,.014],{2:.334},{}),
    ("C3",True): ([.996,.934,.967,.552,.553,.381,.293,.952],{},{}),
    ("C3",False): ([.916,.122,.542,.010,.006,.008,.002,.230],{},{3:.015}),
    ("H1",False): ([.789,.206,.004,.046,.191,.013,.024,.007],{},{4:.872}),
    ("T5",False): ([.800,.116,.079,.028,.014,.004,.009,.201],{4:.894},{}),
}


def replay(recompute):
    os.environ.update(CUDA_VISIBLE_DEVICES="", RERANKER_DEVICE="cpu", RERANKER_USE_FP16="false",
                      HF_HUB_OFFLINE="1")
    from app.lm.reranker_utils import load_reranker_config
    from app.query_process import manual_context, manual_ranking, manual_tables
    from app.query_process.agent.nodes import node_rerank as rank
    from app.query_process.agent.nodes.node_answer_output import select_answer_documents
    from app.query_process.tuning import use_query_profile
    before,cases,catalog = load_suite(D/"chunk_audit_20261215")
    raw_pool = (D/"p27_20261215/independent.json").read_bytes()
    if sha256(raw_pool).hexdigest()!=POOL_SHA:
        raise ValueError("原候选顺序无法核对")
    capture = json.loads(raw_pool.decode("utf8"))
    if not capture["verified"] or capture["seal"] != LOCK:
        raise RuntimeError("P27 输入未通过校验")
    cfg = load_reranker_config()
    if cfg.device!="cpu" or cfg.max_length!=1024:
        raise RuntimeError("离线探针需要使用 CPU 和 1024 token 上限")
    rows = []
    for case in cases:
        code = case["id"]
        if (code,False) not in MEASURED:
            continue
        row = next(r for r in capture["results"] if r["id"]==code)
        src = catalog[case["version"]]
        default = restore([dict(pk=k,score=.1) for k in row["pool"]],src,NEW,"offline")
        if len(default)!=8:
            raise ValueError("P27 候选规模变更")
        # 原备份模拟只读回表，仍由 expand_documents 核对所属 item/version/section 和序号。
        neighbors = restore([dict(pk=k,score=.1) for k in src],src,NEW,"offline")
        prefix = (code,True) in MEASURED
        query = (case["item"]+"，" if prefix else "")+case["query"]
        state = dict(rrf_chunks=default, original_query=query, rewritten_query=query,item_names=[case["item"]])
        reference = deepcopy(state)
        targets = {g["chunk"] for g in case["gold"]}
        trial = {"id":code,"prefixed":prefix}
        for profile in (NEW,PROFILE):
            def scores(q, texts, conf):
                base, windows, head = MEASURED[code,q!=case["query"]]
                raw = [d["title"].strip()+"\n"+d["text"] for d in default]
                wp = manual_tables.extra_pairs(q,default,conf)
                hp = manual_ranking.heading_pairs(q,default,conf) if profile==PROFILE else []
                expected = raw+[text for _,text in wp+hp]
                if expected!=texts or q not in (query,case["query"]):
                    raise ValueError("评分副本结构已变化，需重测")
                return base+[windows[i] for i,_ in wp]+[head[i] for i,_ in hp]
            with use_query_profile(profile),patch.object(manual_context,"_fetch",return_value=neighbors), \
                    patch.object(rank,"score_pairs",rank.score_pairs if recompute else scores):
                result = rank.node_rerank(state)
                if reference!=state:
                    raise ValueError("入参被修改")
                final = select_answer_documents({**state,**result})
                check = pack(final,case,src)
                ranked = result["reranked_docs"]
                trial[profile] = dict(complete=check["complete"], kept=len(ranked),neighbors=check["extra"],
                    target_rank=next((i for i,d in enumerate(ranked,1) if d["source_chunk_id"] in targets),None))
            if not recompute and profile==PROFILE and not check["complete"]:
                raise AssertionError("冻结分数的目标证据缺失")
        rows.append(trial)
        info("replay completed="+str(len(rows)))
    if len(rows)!=4 or not before:
        raise RuntimeError("离线探针配置异常")
    DEST.mkdir(parents=True,exist_ok=True)
    path=DEST/("rescore.json" if recompute else "replay.json")
    path.write_text(json.dumps(dict(recomputed=recompute,rows=rows),indent=2)+"\n",encoding="utf8")
    info("output="+path.name)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--cpu",action="store_true",help="使用本地重排模型重新打分，不访问服务")
    execute(lambda: replay(parser.parse_args().cpu))
