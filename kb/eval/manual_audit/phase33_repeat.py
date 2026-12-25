"""只复测已公开的旧开发题。各题两次额外配对，不覆盖第一次或触碰独立题集。"""
import asyncio
from datetime import datetime
import os
from pathlib import Path

from .catalog import active, execute, fingerprint, info
from .phase29_blind import SEAL, load_suite
from .phase30_holdout import digest
from .phase30_independent import exclusive, model_config
from .phase33_backup import BackupIndex
from .phase33_compare import ARMS, OUT, count_web, measure, revision, summarize

POSITIONS = (5, 13, 15)


async def repeat():
    import torch
    from kb.query_process.main_graph import build_query_graph
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings, encode_bge_texts
    from app.query_process.agent.nodes.node_rerank import score_documents
    app, script = revision(), digest(Path(__file__))
    policy = model_config()
    if torch.cuda.mem_get_info()[0] < 3000*2**20:
        raise RuntimeError("显存不足")
    policy.update(width=1,web_allowed=True)
    info("P33 repeat checking dev snapshot")
    versions,cases,catalog=load_suite()
    selected=[cases[i-1] for i in POSITIONS]
    if [q["kind"] for q in selected]!=["steps","heading","pair"]:
        raise RuntimeError("开发题顺序变化")
    index=BackupIndex(versions)
    graph=build_query_graph()
    encode_bge_texts(["显示器安装"],load_search_settings())
    score_documents("显示器安装",[dict(text="安装底座",title="使用说明",source="local",source_type="milvus")])
    rows={p:[] for p in ARMS}
    with index.bind(),count_web():
        for round_no in (1,2):
            for i,case in enumerate(selected):
                order = ARMS[::-1] if (round_no+i)%2 else ARMS
                for p in order:
                    row=await measure(graph,p,case,catalog,True)
                    rows[p].append(row)
                    info(f"dev repeat={round_no} position={POSITIONS[i]} arm={p} passed={row['passed']}")
    if (app!=revision() or script!=digest(Path(__file__)) or versions!=active()
            or policy!={**model_config(),"width":1,"web_allowed":True}):
        raise RuntimeError("代码、目录或配置漂移")
    report=dict(app=app,script=script,backend="backup",suite="dev_repeat",config=policy,
                seal=SEAL,subset=fingerprint(selected),positions=POSITIONS,rounds=2,
                profiles=ARMS,summary=summarize(rows),rows=rows)
    OUT.mkdir(parents=True,exist_ok=True)
    dest=OUT/("recheck_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    exclusive(dest,report)
    info(f"saved {dest.name}")


def main():
    os.environ.update(BGE_M3_DEVICE="cuda:0",RERANKER_DEVICE="cuda:0",BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true",RERANKER_BATCH_SIZE="2",ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0",TQDM_DISABLE="1")
    asyncio.run(repeat())


if __name__=="__main__":
    execute(main)
