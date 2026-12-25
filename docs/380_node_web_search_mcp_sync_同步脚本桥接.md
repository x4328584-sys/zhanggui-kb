# node_web_search_mcp_sync：同步脚本桥接

位置：`app/query_process/agent/nodes/node_web_search_mcp.py`。

## 输入与输出

输入和输出与异步节点一致；供没有运行中事件循环的普通同步脚本使用。

## 流程

先尝试 `asyncio.get_running_loop()`：未运行事件循环时通过 `asyncio.run(node_web_search_mcp(state))` 创建临时循环，执行并关闭。若已有循环，明确抛出 `RuntimeError`，提示调用方直接 `await node_web_search_mcp(state)`；不嵌套 `asyncio.run`。

本项目现有查询主图使用 `ainvoke/astream`，因此注册的仍是异步节点。FastAPI 内无需转换为同步包装，更不为每次搜索另启一层事件循环。用户提出的同步桥接需求由这个独立入口提供。

## 日志与验证

搜索日志由异步节点完整提供；活动循环保护在资源创建前执行。测试普通同步调用结果，以及在异步函数中调用同步包装时明确报错、无网络请求、无未 await 协程警告。主图使用原异步入口的路线回归测试应继续通过。
