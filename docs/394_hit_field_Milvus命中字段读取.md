# _hit_field：Milvus 命中字段读取

实现：`app/query_process/agent/nodes/node_rrf.py`，供 parse_milvus_results 使用。

输入为命中对象和字段名，输出该字段的值或 None。对象提供可调用 get 时先使用 get(name)；若返回 None 或发生 KeyError/AttributeError，则回退到同名属性。这同时支持普通字典、PyMilvus Hit 的自定义 get，以及 id/score/entity 等属性接口。

不复制或修改对象，不调用网络。其他异常不被无条件吞掉，由标准化流程报告失败。返回值可能包含文档内容，只用于内部解析，不写日志。

辅助函数不单独逐字段记录日志；parse_milvus_results 记录生命周期、数量和异常位置。tests/check_rrf.py 通过命中字典、Hit 对象与包装 ID 场景验证取值及回退。
