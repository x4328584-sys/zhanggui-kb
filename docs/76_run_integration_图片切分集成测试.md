# run_integration：图片节点与切分节点联调

代码：`tests/integration_md_img_split.py`。

输入：源 MD、输出目录、图片配置及切分配置。输出：通过后的 integration_report.json 路径；任何断言失败则抛出异常，不能生成 PASS 报告。

使用项目实际 build_workflow 编译的 LangGraph，无模拟模型或存储。通过 stream 的更新事件核对 dispatch_task → read_markdown → process_images（node_md_img）→ node_document_split 的顺序，并汇总观察状态。两个节点之间的数据传递由真实图完成。

检查原文与初始状态未改动、图片内容去重、摘要写入 Alt、所有引用替换、原文备份、new.md 与状态一致、切片上下文字段与位置正确、切片拼接完整还原图片处理后正文、图片链接未被切断、JSON 与状态一致。随后通过实际 HTTP 读取每张 MinIO 图片，核对 HTTP 200 和 SHA-256。

原始文件按字节检查不变；图片节点的 original.md 备份按读取后的 UTF-8 正文核对，允许输入文件的 UTF-8 BOM 在读取时去除，换行保持不变。

保留测试输出及新上传的测试图片，便于查看，测试不清理业务图片。摘要语义质量仍需人工查看；非空摘要及传递正确不等于内容完全准确。链接有效期沿用 .env 配置。

日志包含阶段开始、完成、失败、耗时和读取进度；报告只包含统计与本地路径，不包含密钥、摘要正文或签名 URL。业务产物 new.md 和 chunks.json 自身包含图片链接。
