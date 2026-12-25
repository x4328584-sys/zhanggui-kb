"""只使用本轮随机测试 Bank，不访问任何个人记忆。"""
import asyncio
import secrets
import time

from app.customer_memory.engine import Engine


async def main():
    engine = Engine()
    scope, doc = secrets.token_hex(32), secrets.token_hex(32)
    try:
        await engine.retain({"scope": scope, "_id": doc, "fact_text":"客户家的客厅面积为45平方米。",
                             "category": "usage_env", "created": time.time()})
        start = time.monotonic()
        result = await asyncio.gather(*(engine.recall(scope, f"客户家客厅面积是多少？查询{i}") for i in range(10)))
        print("10 parallel recalls elapsed", round(time.monotonic()-start, 3), "hits", sum(doc in ids for ids in result))
        assert all(doc in ids for ids in result)
        await engine.delete(scope, doc)
        assert doc not in await engine.recall(scope, "客厅面积多少")
        print("PASS retain, recall and verified delete")
    finally:
        response = await engine.client.delete(engine.bank(scope))
        print("test bank cleanup", response.status_code)
        await engine.client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
