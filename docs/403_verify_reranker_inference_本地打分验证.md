# verify_reranker_inference：本地模型打分验证

实现：`app/tool/download_reranker.py`。

## 输入与输出

输入已完成下载及文件校验的模型目录 `destination: Path`。返回验证报告，包含模型名、目录、设备、测试对数、得分有限性、相关片段是否排名靠前及 `local_files_only` 标记。

此验证只检查模型能够加载并完成基本排序，不用于宣称业务检索精度、吞吐量或全部重排功能已完成。

## 流程

1. 检测 CUDA：可用时使用 `cuda:0` 和 FP16，否则使用 CPU 和 FP32。
2. 通过 `AutoTokenizer`、`AutoModelForSequenceClassification` 从本地目录加载；设置 `local_files_only=True`、`trust_remote_code=False`，模型使用 safetensors。
3. 构造同一中文问题与相关、不相关片段组成的两个固定测试对。
4. 批量分词，按 256 token 截断，在推理模式下执行一次打分。
5. 检查恰有 2 个有限得分，且相关片段得分大于无关片段；否则抛出 `ValueError`。

固定测试文本仅存在于测试代码，不写入日志，也不发送给远程大模型。下载工具由主程序保存报告到 `outputs/reranker-download/inference_check.json`。

## 日志

记录设备、本地加载标记、测试对数、阶段等待耗时和 PASS。模型加载或打分失败时仅记录异常类型和代码位置，不记录文本、模型完整响应或完整状态。

## 验证方式

```powershell
.\.venv\Scripts\python.exe -X utf8 app/tool/download_reranker.py --smoke-test
```

查看报告 `status == "passed"`、`pairs == 2`、`finite_scores == true`、`relevant_ranked_first == true`、`local_files_only == true`，并检查实际设备字段。后续业务节点的 TopK、动态截断、Web 与本地候选合并仍需分别实现和验证。
