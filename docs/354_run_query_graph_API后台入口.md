# run_query_graph：API 后台图执行入口

实现：`app/query_process/api/query_service.py`。旧 `kb/web/query_service.py` 兼容导出同一函数。

输入：本轮独立 WorkflowState、异步 emit(event, data) 回调、stream（默认False）和可选history_store。QueryService.submit负责从请求建立task_id/session_id/original_question/chat_history；QueryService._run创建emit回调并注入同一历史工具。

输出：包含status/answer/citations/images/done_list/running_list等字段的图结果；内部_history仅交给任务层存档。progress/delta通过emit实时进入任务缓冲，函数不抢先发送final。

流程：记录执行阶段与历史条数 → 延迟导入现有 kb.web.query_runner.run_query_graph → 原样转发状态、回调、流式标记与历史依赖 → 由适配器执行LangGraph并转发节点事件 → 返回结果及完成节点数。适配器深复制业务状态，数据库客户端通过Runtime注入，节点返回局部更新。

QueryService._run管理超时、取消、异常分类和存档收尾；只有结果校验与所需存档成功后才发布最终结果。自定义测试runner仍可注入，默认真实执行路径必须经过本API函数。

日志：INFO开始/完成、流式分支、历史条数、结果状态、完成节点数与耗时；ERROR仅异常类型和代码位置。正文、模型响应、URI和客户端对象不入日志。

验证：tests/check_query_api_core.py验证默认服务调用本函数、参数注入、两种响应模式和失败收尾；tests/check_query_runner.py验证真实骨架主图、澄清跳转与事件过滤；tests/check_query_sse_transport.py验证真实TCP逐段推送。查询节点内的识别、检索、重排和生成业务仍为骨架，当前不产生真实模型答案。
