# QueryService._prepare_final / _terminal_frames / _finish

位置：`app/query_process/api/query_service.py`。

输入：runner 结果字典、会话和任务缓冲；发布阶段接受已预检的 payload。

输出：至多一个 final；失败前先发 error。

流程：_prepare_final 在 Mongo 写入前验证 status、答案类型和 JSON 编码，补 ID/历史标记/done_list/message，stub 说明放 stub_message。_terminal_frames 与最终发布共用一套实际 SSE 编码，检查所有附加字段、error 帧、事件数与缓冲总字节，并保守按 history_persisted=false 计算。超限提前转换成固定 failed，done_list 置空保证安全错误也不超限。_finish 只发布该已校验结果并通知订阅者；普通错误也先走同一预检，不再存成功后翻转失败。

日志与验证：INFO 状态/事件数/耗时。验证超大 answer、非字符串 answer、非法状态以及元数据/ID 造成的体积边界都在归档前处理；终态唯一，error+final 均可回放。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
