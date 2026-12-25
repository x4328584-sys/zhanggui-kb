# save_item_backup

代码：`kb/import_process/node_item_name_recognition.py`。

新建独立items_*目录，原子写chunks.json，保留标题、来源、旧切分JSON路径、统计、主体、向量/存储状态及更新后的切片。成功后才回写路径，旧JSON不覆盖。备份中不含服务配置密钥，业务Markdown中的图片链接随切片正常保留。

输入为局部更新、原状态和输出目录；输出新备份 Path。2026-10-10 增加顶层和切片 task_id 备份；缺少 source_path 时写空字符串，不虚构源文件路径。INFO 记录输出位置，异常由入口记录类型/位置，不打印备份正文。tests/check_item_entry.py 验证最小三字段输入、任务编号和无路径备份。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
