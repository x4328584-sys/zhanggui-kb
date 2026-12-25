# parse_item_response

代码：`kb/import_process/node_item_name_recognition.py`。

接受JSON对象或单层JSON代码围栏，提取item_name与最多5个aliases。规范化名称，按casefold去重别名。空值、非JSON、字段类型错误会触发上层重试或兜底。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
