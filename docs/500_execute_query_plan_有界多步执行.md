# execute_query_plan：有界多步执行

输入含query_plan的WorkflowState及可选进度回调；返回subquery_results、evidence_coverage、query_round、reranked_docs/reranked_chunks和单个父节点轨迹，均为局部更新。

计划再校验后按依赖波次执行，最多三题、两题并发、两层依赖。默认执行期限90秒，可用QUERY_PLAN_EXECUTION_TIMEOUT设为5～300秒；服务本身仍有整轮期限。成功题保留；失败题标failed；前置证据缺失标blocked；超时保留已完成结果并结束未完成任务。取消向上传播，不伪装成功。

同步底层库运行在线程池，取消只能停止等待，不能强杀已运行的模型/数据库函数；底层调用仍受原有超时和推理锁约束，迟到结果不会写回父状态。该边界不应描述为GPU任务被立即终止。

INFO记录开始、波次、完成数、输出字段、耗时，等待每10秒记录一次，WARNING仅记录失败类型/位置。SSE只有不含正文的子题进度，没有子题答案或FINAL。验证见 `tests/check_multiquery_execution.py`。
