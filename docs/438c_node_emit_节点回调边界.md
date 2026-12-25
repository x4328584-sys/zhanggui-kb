# node_emit：节点回调边界

函数是 runner 的闭包。输入 event/data，输出 None。delta 转交 forward_delta；final 只记录 DEBUG 延后说明，不推送、不替代最终状态；其他事件不作为答案发布。

服务必须先预检终态容量，再完成 MongoDB 归档，最后发布唯一 final。节点无法通过提前回调绕过该顺序。验证：`tests/check_answer_transport.py` 同时模拟 early final 与完整图返回，完整元数据被保留且外部没有早期 final。
