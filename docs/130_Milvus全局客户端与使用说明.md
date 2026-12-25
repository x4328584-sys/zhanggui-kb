# Milvus全局客户端与使用说明

对应：`全局对象 milvus_client 与 get_milvus_client`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

应用入口先用 python-dotenv 读取项目 `.env`，复用 MILVUS_URI、MILVUS_TOKEN、MILVUS_DATABASE、MILVUS_COLLECTION 及 ITEM_TIMEOUT。无需新增密钥。

## 输出

milvus_client 是进程内唯一共享的管理器；get_milvus_client() 返回它持有的原生 pymilvus.MilvusClient。

## 流程

模块导入仅创建管理器，不建立网络连接。所有业务模块均导入同一全局对象；不要在每个节点自行 new 管理器。原生连接由管理器统一 close，调用者不要直接关闭或切换数据库。进程之间不共享连接；不支持把已连接客户端跨进程传递。此工具不进入 WorkflowState，也不修改已有工作流。

## 日志

首次连接、复用（DEBUG）、关闭及异常位置；不输出 URL、token 或数据正文。

## 验证

离线测试验证全局获取两次返回同一个 SDK 实例；真实只读测试再次验证对象身份。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

## 推荐调用

应用入口配置一次日志并加载 `.env`，后续节点只导入全局对象。假设工作流已有 `item_dense_vector` 和 `item_sparse_vector`：

```python
from pathlib import Path
from dotenv import load_dotenv
from kb.milvus_client import milvus_client
from workflow_logging import configure_logging

load_dotenv(Path("E:/大模型代码/掌柜智库/.env"), override=False)
configure_logging()

# state 是已有工作流状态，不将客户端写入状态。
reqs = milvus_client.build_hybrid_search_requests(
    state["item_dense_vector"],
    state["item_sparse_vector"],
    limit=10,  # 两路各取最多 10 个候选
)
results = milvus_client.hybrid_search(
    reqs,
    ranker_weights=(0.5, 0.5),
    norm_score=True,
    limit=5,  # 融合后最多返回 5 条
    output_fields=["item_name", "file_title"],
)
if results is None:
    print("检索失败，请查看日志")
else:
    hits = results[0]  # 无命中时为空列表
    print("命中数量：", len(hits))

# 仅在整个应用不再使用数据库时关闭，不能在每个工作流节点末尾关闭。
milvus_client.close()
```

低层调用也可使用 `build_hybrid_search_requests(...)`、`get_milvus_client()`、`hybrid_search(client, collection_name, reqs, ...)`。低层通用构建函数默认 Dense COSINE；当前 BGE-M3 集合必须显式传 `dense_params={"metric_type": "IP"}`，或直接使用上面的管理器方法自动适配。

`norm_score=True` 归一化各路搜索分数；它不会改变 BGE-M3 原始 Sparse 权重。权重的顺序始终是 Dense、Sparse。

当前只完成共享客户端与检索工具，未增加新的问答/召回工作流节点；既有主体入库逻辑仍使用原先的 REST 接口。

构建包含外部字符串的过滤条件时，使用 `kb.milvus_filters` 的 `build_milvus_string_eq_filter` 或 `build_milvus_string_in_filter` 后传入 `expr`，避免手工添加引号。底层 `escape_milvus_string` 返回带外层双引号的完整字面量，见 [字符串转义说明](146_escape_milvus_string_字符串转义.md)。

