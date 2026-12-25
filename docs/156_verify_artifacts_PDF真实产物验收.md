# verify_artifacts：PDF 全流程真实产物验收

文件：`tests/check_pdf_live_artifacts.py`。

## 输入与输出

输入本次独立运行目录，包含 source_inspection.json、full/ 下的 PDF 解析与主体备份。成功返回脱敏报告字典；任何不一致抛错。

## 流程

1. 对照源文件 SHA-256，确认 PDF 未改变。
2. 要求主体实际来源为 llm、入库状态 stored，且没有缺配置或主体警告。
3. 拼接所有切片完整还原 new.md，核对起止字符位置、每片 item_name/task_id 和原 PDF 来源路径。
4. 对照原始 Markdown 图片与清单，检查去重哈希、替换数量；重新解析图片 Alt，确认每份摘要完整保留，包括转义符号。
5. 实际读取全部 MinIO 图片链接，确认 HTTP 200、大小限制及 SHA-256 相同。
6. 通过全局 Milvus 客户端按文档主键查询，核对记录唯一、主体名称、metadata.task_id、chunk_ids 和 Dense/Sparse 数值；允许 float32 精度误差。
7. 执行带文档主键过滤的 Dense/Sparse 加权混合检索，确认能召回本记录；最后关闭连接。

仅验证已有产物，不重复调用大模型，不向业务数据库写入，不删除图片。报告中的模型标识对应本次经用户确认的临时 qwen3-vl-plus 测试，后续换模型运行应同步更新测试配置记录。

## 日志

INFO 记录图片检查进度、数据库回读结果数量、耗时和报告位置。SDK 异常经脱敏处理，不输出签名 URL、向量、正文或凭据。断言失败仅记录类型及代码位置。

## 验证

`.venv/Scripts/python.exe tests/check_pdf_live_artifacts.py --run-dir outputs/live_pdf_20261010_200410_d393db71`。
实际结果见同目录 live_validation_report.json 和 docs/158 的验收记录。仅在所有检查通过后输出 PASS。
