# download_reranker：下载重排序模型

实现：`app/tool/download_reranker.py`。

模型使用 [BAAI/bge-reranker-v2-m3 官方模型](https://huggingface.co/BAAI/bge-reranker-v2-m3)，通过 ModelScope 同名仓库下载。重排序模型接收“问题、候选片段”文本对，输出相关性得分，供后续对已召回候选重新排序。本工具只准备模型文件，不实现 `node_rerank` 节点业务。

## 输入与输出

输入 `destination: Path`，展开用户目录并解析为绝对路径。输出下载并通过完整性校验的目标目录。默认配置位置为项目 `models/bge-reranker-v2-m3`；可由 `.env` 的 `RERANKER_MODEL_PATH` 或 `--model-dir` 指定。

## 流程

1. 创建目标目录，通过 `HubApi.list_repo_files` 取得 `BAAI/bge-reranker-v2-m3` 的 `master` 文件清单。
2. 仅保留 8 个白名单文件，校验大小与 SHA-256 字段的格式。
3. 使用 `snapshot_download`、`allow_patterns` 和 4 个下载工作线程下载或复用已有文件。
4. 调用 `verify_reranker_files` 对照上游大小、哈希逐项核验，并解析 JSON 配置。
5. 先写临时清单，再替换 `download_manifest.json`，保存来源、请求版本、文件大小和哈希。

本次上游白名单总大小为 **2,293,259,414 字节，约 2.14 GiB**。运行时以实时取得的上游清单为准。`master` 是可变化的版本引用；清单保留本次实际文件哈希，但不能把这个引用视作固定提交版本。

## 日志与异常

记录模型名、文件数量、总字节数、目标目录、阶段进度、校验数量及清单输出位置。下载期间临时提高 `modelscope_hub.download` 日志级别，防止 SDK 失败日志输出完整请求地址；在 `finally` 恢复原日志级别。项目仍保留阶段提示与安全异常日志。

任何下载或校验异常向上传递，不生成成功结论。可再次执行并复用已下载文件；只有全部校验通过后才写入新的成功清单。

## 验证方式

```powershell
.\.venv\Scripts\python.exe -X utf8 app/tool/download_reranker.py
.\.venv\Scripts\python.exe -X utf8 app/tool/download_reranker.py --model-dir models/bge-reranker-v2-m3 --smoke-test
```

核对 8 个文件、清单中的官方哈希比对标记，并查看 `outputs/reranker-download/logs/`。再次运行可验证缓存复用与重新校验。本函数不修改 Milvus、MongoDB 或现有工作流状态。
