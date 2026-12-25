# validate_entities：主体白名单

代码：`app/query_process/dialogue/state.py`。

输入为实体字典列表，默认最多9个候选，已确认列表最多3个。输出为深复制的标识、名称、来源、分数、别名、原查询名和匹配方法。拒绝未知字段、非法类型、非有限分数、过长文本及不允许的来源，不保存向量、正文或客户端对象。

该校验只验证格式，实体可信性由只读 Milvus 对齐或上轮服务器候选选择建立，不能把通过格式校验等同于查库成功。日志由调用阶段记录数量，不能输出名称或完整对象。验证见 `tests/check_intent_flow.py` 和 `tests/check_intent_tools.py`。
