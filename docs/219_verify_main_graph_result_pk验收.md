# verify_main_graph_result

实现位置：`main_graph.py`。

## 输入

最终 WorkflowState、完成节点列表、配置。

## 输出

成功返回数量、维度、检索命中数和版本；不一致抛出 ValueError。

## 流程

逐片检查整数 pk、字符串 chunk_id 与 source_chunk_id 相等；备份、数据库回读及混合检索统一使用 pk。

## 日志

已读数量/预期数量、结果、耗时、失败位置。

## 验证

主图4组离线用例，真实v3备份回读及检索。
