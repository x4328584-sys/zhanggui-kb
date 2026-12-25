"""对运行中的完整服务做十路压测。须使用专用测试客户和已有知识库中的真实商品名。"""
import asyncio
import os
import time
from uuid import uuid4

import httpx


async def run():
    model = os.environ["ZG_TEST_CATALOG_MODEL"]
    topic = os.getenv("ZG_TEST_CATALOG_QUESTION", "适用面积是多少？").strip()
    token = os.environ["ZG_MEMORY_TEST_TOKEN"]
    if not token or not model.strip() or not topic:
        raise ValueError("测试客户或已知商品型号缺失")
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000",
                                headers={"Authorization":"Bearer "+token},
                                timeout=180, trust_env=False) as client:
        # 测试客户需要预先存有“我家客厅45平米”，脚本不创建、修改或清除任何既有记忆。
        preflight = await client.get("/memories", params={"keyword":"客厅45平米"})
        preflight.raise_for_status()
        data = preflight.json()
        if not data["total"] or any(data[k] for k in ("waiting", "pending", "failed", "running")):
            raise RuntimeError("测试客户记忆为空或尚未同步")
        async def query():
            start = time.monotonic()
            sid = "load_" + uuid4().hex
            reply = await client.post("/query", json={"session_id":sid,"is_stream":False,
                "query":f"结合我家客厅的面积，{model} 的说明书中{topic}"})
            reply.raise_for_status()
            result = reply.json()
            assert result["session_id"] == sid and result["status"] == "completed", "session"
            assert any("45平米" in m["text"] for m in result["memory_refs"]), "recall"
            assert any(c["source_type"] != "web" for c in result["citations"]), "citation"
            assert "node_search_embedding" in result["done_list"] or "node_execute_query_plan" in result["done_list"], "search"
            return time.monotonic() - start

        results = await asyncio.gather(*(query() for _ in range(10)), return_exceptions=True)
        seconds = [v for v in results if isinstance(v,float)]
        print("succeeded",len(seconds), "max seconds", round(max(seconds,default=0),3),
              "failures", [str(v) if isinstance(v, AssertionError) and str(v) in
                           {"session","recall","citation","search"} else type(v).__name__
                           for v in results if isinstance(v,Exception)])
        assert len(seconds) == 10


if __name__ == "__main__":
    asyncio.run(run())
