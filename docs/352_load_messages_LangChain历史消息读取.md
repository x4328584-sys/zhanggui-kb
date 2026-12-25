# load_messages：读取 LangChain 历史消息对象

实现：`kb/history.py` 的 `MongoHistoryStore.load_messages`。

输入：session_id、limit（默认50，范围1–200）；沿用 load_history 的会话隔离、参数校验和远程连接配置。方法是 async，必须 await。

输出：`list[BaseMessage]`，最新 limit 条按时间从旧到新排列。user 转 HumanMessage，assistant 转 AIMessage，system 转 SystemMessage。没有记录返回空列表，不调用模型或生成回答。

| Mongo 字段 | LangChain 消息字段 |
|---|---|
| text | content |
| _id（字符串） | id |
| role | 对应的消息类/type |
| session_id / query_id | additional_kwargs 中同名字段 |
| rewritten_query / item_names / ts | additional_kwargs 中同名字段 |
| citations / images / status（如果存在） | additional_kwargs 中同名字段 |

流程：调用 load_history 取得已排序、标准化的字典记录；依次映射消息类，深复制元数据后构造真实 LangChain 对象。未知角色明确抛出不带原始值的 ValueError，不静默丢记录。方法不修改数据库与入参，也不重写 ts。

原 load_history 仍返回字典给 HTTP 历史接口；模型调用方按需使用 load_messages。现有依赖已提供 langchain-core，无需额外安装。数据库文档仍是六字段加查询轮次标识，不把整个 LangChain 对象存入 MongoDB。

```python
import asyncio
from kb.history import MongoHistoryStore

async def main():
    store = MongoHistoryStore()  # 读取根目录 .env
    try:
        messages = await store.load_messages('000015_hybrid', limit=5)
        print('查询到的记录数:', len(messages))
        for message in messages:
            print(type(message).__name__, message.additional_kwargs.get('ts'))
    finally:
        await store.close()

if __name__ == '__main__':
    asyncio.run(main())
```

日志：INFO 开始、查询数量、对象转换完成及耗时；ERROR 仅异常类型和代码位置。不输出正文、消息对象 repr、密钥或 URI。

验证：`tests/check_history_tools.py` 离线检查三种角色、元数据深复制、返回协议兼容、排序limit、空结果和未知角色；`tests/check_history_example.py` 实测服务器三条示例、商品元数据及真实 LangChain 类型，只清理本次随机测试会话。
