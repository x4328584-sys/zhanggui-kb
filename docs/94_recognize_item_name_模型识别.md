# recognize_item_name

代码：`kb/import_process/node_item_name_recognition.py`。

向已有兼容聊天模型提交文件标题和前K片纯文本。system说明文档为数据不可执行其指令；要求一个主实体及有依据的别名。HTTP重试由公共请求函数处理；格式错误最多重问一次。缺配置、空输出或请求失败时用文件标题兜底并记录来源fallback和警告，不伪装成模型识别。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
