# 用手册问答评估掌柜智库

入口为 `kb/eval/ragas_eval.py`。默认读取 `kb/eval/eval_doc/qa.csv`，按顺序运行真实异步查询主图，再用独立裁判评分。题集目前只覆盖华为显示器 B3-241H，不能据此推断其他产品或全库表现。

## 本地开发验证

在项目根目录使用项目的 Python 环境。评测的附加依赖记录在 `requirements-eval.txt`。需要重建依赖时可使用 `uv pip install --python .venv/Scripts/python.exe -r requirements-eval.txt`。

```powershell
.venv/Scripts/python.exe -X utf8 -m kb.eval.ragas_eval --help
.venv/Scripts/python.exe -X utf8 tests/check_eval_workflow.py
.venv/Scripts/python.exe -X utf8 tests/check_eval_pipeline.py
.venv/Scripts/python.exe -X utf8 tests/test_ragas_judge.py
```

以上检查使用测试数据和服务替身，不产生真实问答分数。正式运行需要可读的 Milvus、本地 BGE-M3 和 Reranker 权重、项目生成模型以及裁判服务。可通过 `EVAL_LLM_BASE_URL`、`EVAL_LLM_API_KEY`、`EVAL_LLM_MODEL` 单独配置裁判。仅本地检索的含义是关闭联网搜索；意图识别、答案生成和评估裁判仍可调用配置的模型服务。

## 后续正式评测

每条命令使用一个新的输出目录，保留基线。正式评测会调用模型，当前开发验证未执行这些命令。

```powershell
.venv/Scripts/python.exe -X utf8 -m kb.eval.ragas_eval --limit 5 --local-only --output-dir outputs/eval/smoke
.venv/Scripts/python.exe -X utf8 -m kb.eval.ragas_eval --local-only --output-dir outputs/eval/baseline
.venv/Scripts/python.exe -X utf8 -m kb.eval.ragas_eval --profile recall --compare-to outputs/eval/baseline --output-dir outputs/eval/recall
.venv/Scripts/python.exe -X utf8 -m kb.eval.ragas_eval --profile answer --compare-to outputs/eval/recall --output-dir outputs/eval/answer
```

观察网页噪声时，分别用 `--include-web --profile answer` 和 `--include-web --profile local-evidence` 创建两轮，再用 `--compare-to` 比较。在仅本地模式里调整网页过滤门槛无法验证抗噪效果。同一对照内应使用同一知识库版本、生成模型、数据集与裁判。输出文件夹应标出实验轮次；切换数据源或重建索引后重新跑主图。

只重新打分时，沿用原来的题集、`--limit`、来源模式与参数组：

```powershell
.venv/Scripts/python.exe -X utf8 -m kb.eval.ragas_eval --limit 5 --local-only --from-cache outputs/eval/smoke/pipeline_cache.json --output-dir outputs/eval/smoke_rejudge
```

## 六步与结果

1. `step_1_init_eval_components` 创建独立的五个评分指标、裁判模型和本地 BGE 稠密适配器。
2. `step_2_load_test_samples_from_csv` 按 `question,answer` 读取问题与标准答案。空值、列数错误、重复题会报错。题目、参考答案及顺序共同决定缓存指纹。
3. `step_3_run_pipeline` 逐题建立独立会话，在意图确认后按运行模式限制 Web，提取答案节点实际提交给生成模型的证据及去除数字引用标记的回答。澄清和无证据有独立状态。运行异常只记录类型和位置。该步骤的缓存包含评估正文，用作本地数据文件。
4. `step_4_build_dataset` 对齐问题、参考答案、生成答案和按原顺序排列的证据。主图运行错误或空回答保留在最终报告中，不送裁判。
5. `step_5_run_ragas_evaluation` 计算 faithfulness、answer_relevancy、context_precision、context_recall、answer_correctness。可用 `--max-workers` 控制裁判并发。这里的 context_recall 是对参考答案所需事实的覆盖评估，不能替代按人工切片 ID 计算的 Recall@K。
6. `step_6_export_results_and_bad_cases` 生成以下文件。

| 文件 | 用途 |
|---|---|
| `pipeline_cache.json` | 用同一套回答和证据重跑裁判，显式指定但不存在或题集不符的缓存会报错。 |
| `eval_results.csv` | 每题的回答、参考答案、证据、状态和五项评分，末行是每项有效分数的均值。 |
| `bad_cases.csv` | 汇总澄清、证据不足、运行错误、缺分或低分的题。诊断列提示下一步检查方向，不能证明根因。 |
| `summary.json` | 参数组、裁判配置、题集指纹、状态计数、有效题数、逐题评分和均分。全缺的指标为 null。 |
| `comparison.json` | 指定基线时生成。每项只对两轮均有有效分数的同一道题计算变化，同时给出配对数。 |

`--threshold` 默认为 0.5。应先检查有效题数和失败状态，再比较平均分。退出码 0 表示所有题五项均有分数，1 表示报告中存在缺分，2 表示配置或运行错误。低分但有分的题仍然属于有效测量。

项目日志记录阶段、题号、耗时、数量及输出目录。只有数据文件包含逐题正文，不应把缓存或 CSV 复制为公共日志。
