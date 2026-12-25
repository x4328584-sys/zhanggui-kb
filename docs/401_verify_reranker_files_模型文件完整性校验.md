# verify_reranker_files：模型文件完整性校验

实现：`app/tool/download_reranker.py`。

## 输入与输出

输入目标目录 `destination: Path`，以及从 ModelScope 上游清单取得的 `expected_sizes` 和 `expected_hashes`。两份字典的键都必须与下载白名单的 8 个文件完全一致。

返回 `{文件名: {"bytes": 文件大小, "sha256": 实际哈希}}`，供下载清单保存。缺文件、大小不符、哈希不符或 JSON 无法解析会抛出异常，阻止报告下载成功。

## 流程

1. 验证两份预期清单均包含完整白名单。
2. 逐个检查目标是文件、大小大于 0 且与预期一致。
3. 对 JSON 配置文件做语法解析。
4. 通过流读取计算 SHA-256，与上游 SHA-256 比较。
5. 全部通过后返回核验结果。

白名单包括 `model.safetensors`、`config.json`、`configuration.json`、`tokenizer.json`、`tokenizer_config.json`、`special_tokens_map.json`、`sentencepiece.bpe.model`、`README.md`。不额外下载另一套 `.bin` 或 ONNX 权重。

## 日志

INFO 记录每个文件名、已校验数量及字节数；函数装饰器记录开始、结束和耗时。校验异常只记录类型与代码位置，不打印文件内容或上游响应。

## 验证方式

执行下载工具后，检查目标目录的 `download_manifest.json`：应有 8 个文件，`upstream_sha256_verified` 为 `true`。日志中应有 8 条校验完成记录。实际模型加载另由 `verify_reranker_inference` 验证，文件完整性通过不代表检索效果评估完成。
