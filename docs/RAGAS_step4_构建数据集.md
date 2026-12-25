# Step 4  对齐评估数据集

`step_4_build_dataset(samples, pipeline_results)` 逐行关联题目、参考答案、模型回答及有序检索上下文，输出内存中的 Hugging Face `Dataset`。输入样本字段为 `question` 和 `ground_truth`，推理结果的 `answer` 和 `contexts` 是与样本等长的两列，每个上下文是一组字符串。

入口拒绝零样本、错位行数、空题目、空参考答案以及非字符串回答或上下文。数据集保留原始顺序，支持零条上下文。输入对象不会被修改。调用方可事先跳过推理失败的行，再将结果按原行号回填。

输出列为 `question,answer,contexts,ground_truth`。后续调用 RAGAS 0.2.15 时，框架将它们映射为 `user_input,response,retrieved_contexts,reference`。此步骤不读写文件，不调用外部 API。日志只记录行数、无上下文题数、耗时及异常类型与位置。

运行 `tests/test_ragas_judge.py` 中的 `test_dataset_alignment` 可验证空上下文、类型错误和行数不匹配的处理。五指标测试另外验证了与 RAGAS 实际转换接口的衔接。
