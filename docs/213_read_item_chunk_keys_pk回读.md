# read_item_chunk_keys

实现位置：`kb/import_process/milvus_auto_import.py`。

## 输入

客户端、item_name、配置；可选 version。

## 输出

dict[int, tuple[str,str]]，键为 pk，值为源编号和 task_id。

## 流程

Strong 分页查询 pk/source_chunk_id/task_id；校验主键整数范围和唯一性；关闭迭代器。

## 日志

阶段、读取进度、耗时、异常类型与位置。

## 验证

版本入库离线测试和真实逐片回读。
