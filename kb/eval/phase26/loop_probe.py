"""不调用外部网络。只对照模型客户端初始化是否复用相同的证书配置。"""
import asyncio
import httpx
from time import perf_counter

from app.lm.answer_utils import model_tls
from kb.eval.phase25.common import execute,log,save,require
from .concurrency import PoolProbe,OUT,heartbeat,stats


async def probe(cached, pool):
    pool.reset()
    elapsed = []
    lag = []
    async def request():
        key = await model_tls() if cached else True
        start = perf_counter()
        async with httpx.AsyncClient(verify=key, follow_redirects=False):
            elapsed.append((perf_counter()-start)*1000)
            await asyncio.sleep(.01)
    tick = asyncio.create_task(heartbeat(lag))
    await asyncio.sleep(0)
    try:
        start = perf_counter()
        await asyncio.gather(*(request() for _ in range(10)))
        seconds = perf_counter()-start
        await asyncio.sleep(.02)
    finally:
        tick.cancel()
        await asyncio.gather(tick,return_exceptions=True)
    return dict(creation_ms=stats(elapsed),lag_ms=stats(lag),elapsed=round(seconds,3),
                submissions=len(pool.delays))


async def main():
    pool=PoolProbe()
    asyncio.get_running_loop().set_default_executor(pool)
    await model_tls()
    path=OUT/"loop.json"
    require(not path.exists(),"不覆盖已有结果")
    rows=[]
    for cached in (False,True,True,False):
        row = await probe(cached,pool)
        log("复用信任配置",cached,"总时间",row["elapsed"],"循环最大延迟毫秒",row["lag_ms"]["maximum"])
        rows.append(dict(cached=cached,**row))
    save(path,rows)


if __name__=="__main__":
    execute(lambda:asyncio.run(main()))
