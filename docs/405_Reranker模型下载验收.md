# Reranker 模型下载验收

日期：2026-11-10。范围为新增 `app/tool/download_reranker.py`、下载重排模型、配置本地路径及验证模型可用性；不包含 `node_rerank` 完整业务实现。

## 实际结果

- 模型：`BAAI/bge-reranker-v2-m3`；来源为 ModelScope 同名仓库。
- 本地位置：`E:/大模型代码/掌柜智库/models/bge-reranker-v2-m3`。
- 白名单 8 个文件，总大小 **2,293,259,414 字节**；未重复下载 `.bin` 或 ONNX 权重。
- 8 个文件大小和上游 SHA-256 全部匹配，配置 JSON 可解析。
- `.env` 已设置 `RERANKER_MODEL_PATH`，其他配置值保持不变；`.env.example` 已补充相对路径示例。
- CUDA 本地加载与两组中文文本对打分验证通过：得分均为有限数值，相关片段排名高于无关片段。

## 执行与证据

```powershell
.\.venv\Scripts\python.exe -X utf8 app/tool/download_reranker.py --smoke-test
```

最终复验退出码 0，整体约 10.35 秒，其中缓存复用及哈希校验约 5.47 秒、本地推理验证约 4.87 秒。该耗时来自复用已有文件的执行，不代表首次完整下载耗时。

- 文件清单：`models/bge-reranker-v2-m3/download_manifest.json`，`upstream_sha256_verified=true`。
- 推理报告：`outputs/reranker-download/inference_check.json`，`status=passed`、`device=cuda:0`、`pairs=2`、`local_files_only=true`。
- 最终日志：`outputs/reranker-download/logs/workflow_20261110_204006_f4210547.log`。

另在临时目录进行 3 项校验逻辑检查：完整的 8 文件清单被接受，同大小但内容损坏的权重被 SHA-256 校验拒绝，截断权重被大小校验拒绝。上述负向检查没有修改实际下载的模型文件。

## 后续边界

模型已准备好；本次不将 `node_rerank` 的候选合并、批量相关性打分、动态截断或状态更新声明为完成。固定两对文本的检查属于可运行性验证，不能替代后续业务检索效果评估。
