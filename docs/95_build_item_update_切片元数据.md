# build_item_update

代码：`kb/import_process/node_item_name_recognition.py`。

输入为已校验状态、名称、别名、识别来源，输出主体字段及深复制 chunks 的局部更新。对规范化名称 casefold 后 SHA-256 生成实体 ID；有源路径时保持原来的绝对路径哈希，无源路径时对 "task:" + task_id 取哈希。同任务重试沿用编号，不同无路径文档使用不同编号。

深复制切片并加入 item_name、item_id、item_aliases、item_document_id、task_id；顶层也回填 task_id。原内容、位置、标题层次和输入状态不变。路径移动会改变文档 ID；名称哈希不代表语义别名自动合并。

日志：输入校验 DEBUG 数量，入口阶段 4/6 记录回填片数；异常由节点记录类型和位置，不记录内容。新增验证：tests/check_item_entry.py 覆盖任务传播、无路径幂等、不同任务隔离、已有路径算法兼容和深复制。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
