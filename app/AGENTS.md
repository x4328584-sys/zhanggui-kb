# 应用层

- 组装子题时复制会被写入的嵌套数据。子题从空历史、空召回结果开始，检索范围不得超出父题已确认的商品。保留父问题及其他子题的数据。
- 按依赖分批执行，缺前置证据时阻断依赖项。保留已成功项，取消向上传播，迟到结果不得改写父状态。
- 子题只上报脱敏进度，父流程负责统一答案、归档和唯一终态。不得在流式进度里暴露子题正文或答案。
- 相关说明见 `docs/495_build_subquery_state_隔离检索状态.md` 和 `docs/500_execute_query_plan_有界多步执行.md`。优先验证 `check_multiquery_execution.py` 和 `check_multiquery_answer.py`。
