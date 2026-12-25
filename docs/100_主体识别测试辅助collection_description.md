# collection_description

代码：`tests/check_items.py`。

按Milvus REST Describe字段结构生成测试响应，用于维度、模型指纹及集合匹配检查。测试响应不是实际Milvus验收结果。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
