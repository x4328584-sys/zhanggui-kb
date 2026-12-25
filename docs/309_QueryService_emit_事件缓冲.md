# QueryService._emit

位置：`app/query_process/api/query_service.py`。

输入：progress/delta/final 和字典数据。

输出：缓冲事件或待收尾终态。

流程：progress 补 done_list/running_list；非流式过滤 delta；final 暂存待持久化；预留 error+final 名额及字节，溢出失败。

日志与验证：DEBUG 类型/序号。验证并行节点集合、非流式过滤、溢出和重复 final。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
