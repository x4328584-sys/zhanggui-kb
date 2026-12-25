# execute_import

实现：`kb/web/file_import_service.py`。

## 输入

WorkflowState(task_id/source_path)、输出目录、progress_callback。

## 输出

run_main_graph最终状态。

## 流程

复用现有模型、图片、MinIO和Milvus .env；先检查必要配置；传MinerU API配置，调用已实现的主图和最终验收。不会另建一套节点/状态，不使用SSH。

## 日志

沿用全部节点日志和15秒主图等待心跳；缺项只记录配置名称。

## 验证

HTTP→真实LangGraph→内存Milvus端到端测试；外部模型调用替身。
