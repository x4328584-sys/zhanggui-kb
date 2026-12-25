"""不占用服务端口。正式 Hindsight 回调走已运行的 GPU，实验检索固定 CPU。"""
import asyncio
import os
from kb.eval.phase25.common import Catalog,execute,log,save,require
from kb.eval.phase25.runtime import device_setup
from .concurrency import OUT,PoolProbe,compare
from .mixed import combined,batches


async def main():
    from app.lm.reranker_utils import score_pairs,load_reranker_config
    from kb.import_process.bge_embeddings import encode_bge_texts
    device_setup("cpu")
    pool=PoolProbe()
    asyncio.get_running_loop().set_default_executor(pool)
    cat=Catalog()
    require(cat.s.bge_device=="cpu" and load_reranker_config().device=="cpu","仅允许隔离 CPU 模式")
    log("CPU 预热，不加载第二套 GPU 模型")
    encode_bge_texts(["设备预热"],cat.s)
    score_pairs("设备预热",["内部预热"],load_reranker_config())
    dest=OUT/"online.json"
    if not dest.exists():
        batch=await batches()
        log("批处理结果最低余弦",batch["min_cosine"])
        result=await combined()
        result["cpu_batch"]=batch
        save(dest,result)
        log("真实联合召回",result["recall"],"商品",result["product"],"同时命中",result["both"])
        require(result["both"]==10 and result["bank_deleted"] and batch["min_cosine"]>.99,"分设备验证不完整")
    path=OUT/"cpu_concurrency.json"
    if not path.exists():
        data=await compare(pool,path)
        require(not any(g["errors"] for g in data["groups"].values()),"有主图异常")
    cat.check()


if __name__=="__main__":
    os.environ["CUDA_VISIBLE_DEVICES"]=""
    execute(lambda:asyncio.run(main()))
