# build_query_final：答案聚合

位置：`kb/web/query_runner.py`。输入 WorkflowState，输出可交给服务的结果字典：answer、status、citations、image_urls、兼容 images、history_assistant_saved、mode，以及内部 `_history`。

沿用答案状态与长度检查，引用只保留公开字段；图片统一安全清洗。改写问题优先 rewritten_query，兼容 rewritten_question；主体优先 item_names，兼容 confirmed_entities。历史保存标记仅在节点明确返回 True 时为真。stub 保留流程验证提示，真实答案 mode 为 live。

日志仅记录状态、图片数和引用数。验证：`tests/check_query_runner.py` 与 `tests/check_answer_transport.py` 的公开字段、图片一致性及新旧上下文字段优先级场景。
