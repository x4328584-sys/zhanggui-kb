# QueryService._prepare_final：答案容量预检

输入任务、会话与聚合结果，输出标准化且可发布的 payload。位置：`app/query_process/api/query_service.py`。

清除内部 _history，补齐进度和公开状态；图片使用 image_urls 优先并同步 images。history_assistant_saved 严格转为布尔。预检使用与发布完全相同的 SSE 编码，并将两个历史标记按较长的 False 测量。容量不足改为 EVENT_BUFFER_LIMIT，正文和图片清空，因此后续不会保存成功助手答案。

日志仅记录任务标识和容量失败。验证：`tests/check_answer_transport.py` 的超大答案场景及既有 `tests/check_query_history.py` 的容量一致性测试。
