# Step 5  执行 RAGAS 评分

`step_5_run_ragas_evaluation(dataset, metrics, llm, embeddings, max_workers=2)` 接收 Step 4 的数据集和 Step 1 的组件。输出原生 `EvaluationResult`，其中 `.scores` 保留输入顺序，`.to_pandas()` 提供行级数据。此步骤不写盘。

| 指标列 | 评估问题 |
| --- | --- |
| faithfulness | 回答中的事实能否由已检索上下文支持？ |
| answer_relevancy | 根据回答推导的问题是否与原问题相符？ |
| context_precision | 参考答案相关的切片是否排在较前位置？ |
| context_recall | 参考答案的事实能否在检索切片中找到？ |
| answer_correctness | 回答与参考答案的事实和语义是否一致？ |

RAGAS 在任务级限制并发，默认可同时运行两个“题目 × 指标”任务。单个指标可能向裁判发出多个请求。每个指标任务超时为 120 秒，RAGAS 的重试上限为 3。单项失败时该项为 NaN，同题其他指标继续执行，报表层负责标记。真实评分会将该题所需的问题、回答、上下文或参考事实发送到已配置的裁判端点。关闭联网检索不会关闭此裁判调用。

INFO 记录任务数、并发上限、执行期间每 15 秒的已返回任务数和耗时，以及最终返回行数。日志不打印问题、模型回复、异常消息和 HTTP 请求内容。失败的指标任务仅记录序号、异常类型和 SDK 代码位置，最后汇总无效得分数量。

离线测试 `tests/test_ragas_judge.py` 运行实际 RAGAS 五项指标和实际 OpenAI 兼容协议封装，以内存传输和固定向量代替外部资源，断言合成题的五列数值、原始题序和无外网连接。`test_sdk_failure_records_only_metadata` 覆盖异常正文的日志脱敏。
