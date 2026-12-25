# main_graph 真实全流程验收

日期：2026-10-10。输入：E:/BaiduNetdiskDownload/迅饶网关与小米产品通讯配置说明.pdf。使用项目.env中已有服务；本次重新调用MinerU、图片模型、文本模型、MinIO、本地BGE-M3及Milvus，没有复用以前的切片向量。

结果：PASS，进程退出码0，6个图节点完成，总耗时116.515秒。

| 图节点 | 耗时（秒） | 结果 |
| --- | ---: | --- |
| dispatch_task | 0.015 | 识别PDF分支并生成任务ID |
| parse_pdf | 8.844 | MinerU API解析完成 |
| process_images | 98.141 | 20张图片摘要、上传和替换完成 |
| node_document_split | 0.062 | 34个切片，原文覆盖校验通过 |
| node_item_name_recognition | 7.938 | LLM主体识别、主体及切片双向量生成、主体入库 |
| node_import_milvus | 1.078 | 34片入库、AutoID回填、候选备份和版本发布 |

节点执行后额外验收：1024维Dense及非空Sparse、最终状态、Markdown落盘、JSON候选备份、生效版本34条完整回读、一次Dense/Sparse混合检索（返回5条且全部来自本次生效版本）。总耗时含最终验证，节点耗时仅为图执行阶段。

切分有一条WARNING：13片短于200字符，为保留标题边界不跨章节合并。这属于可继续提示，无ERROR。此前固定向量专项测试是35片；此次图片摘要重新生成，增强Markdown长度和分片边界会变化，当前34片已通过原文覆盖与34/34入库验证。

日志摘录：

```text
2026-10-10 22:55:44 | INFO | [main_graph] 节点完成 | 进度=1/6 | 节点=dispatch_task
2026-10-10 22:55:53 | INFO | [main_graph] 节点完成 | 进度=2/6 | 节点=parse_pdf
2026-10-10 22:57:31 | INFO | [main_graph] 节点完成 | 进度=3/6 | 节点=process_images
2026-10-10 22:57:31 | INFO | [main_graph] 节点完成 | 进度=4/6 | 节点=node_document_split
2026-10-10 22:57:39 | INFO | [main_graph] 节点完成 | 进度=5/6 | 节点=node_item_name_recognition
2026-10-10 22:57:40 | INFO | [main_graph] 节点完成 | 进度=6/6 | 节点=node_import_milvus
2026-10-10 22:57:40 | INFO | [verify_main_graph_result] 验收通过 | 切片=34 | 图片=20 | Dense维度=1024 | 检索命中=5
2026-10-10 22:57:40 | INFO | [main_graph] 全流程完成 | 状态=PASS | 节点=6 | 总耗时=116.52s
```

上面摘录省略了统一run编号和部分耗时字段。完整产物：

- [完整日志](../outputs/main_graph_kr5jsadk/logs/workflow_20261010_225544_0061271e.log)
- [结构化测试报告](../outputs/main_graph_kr5jsadk/main_graph_report.json)
- [入库切片备份](../outputs/main_graph_kr5jsadk/milvus_import_ubqpicyg/chunks.json)
- [增强Markdown](../outputs/main_graph_kr5jsadk/pdf_eswoicx6/document/new.md)

代码与逻辑说明：201～207。离线测试还覆盖PDF/Markdown两条分支、Windows换行、输入不变、失败停止下游、日志脱敏以及配置失败报告。
