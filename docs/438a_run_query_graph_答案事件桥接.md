# run_query_graph：答案事件桥接

位置：`kb/web/query_runner.py`。输入状态、异步事件回调、stream 标记和共享历史实例。输出完整聚合结果、done_list 和空 running_list；不发布 final。

对状态深拷贝后设置 is_stream，运行上下文注入 node_emit 和延迟存档标记。现有八节点进度与澄清短路保留。节点直接 delta 与旧模型/custom 事件统一去重；意外早期 final 被忽略，避免覆盖图结束后的历史元数据和节点进度。默认 Web stub 未改变。

日志覆盖节点进入/完成、进度和聚合，不记录模型内容。验证：`tests/check_answer_transport.py`、`tests/check_query_runner.py`、`tests/check_query_api_core.py`；检查原状态不变、非流式无增量、早期终态不外发。
