# validate_dependency_quotes：依赖原文核对

输入经编号选择恢复的 sufficient/quotes、可回查的真实证据映射和前置子题ID；输出去重后的原文摘录。每个直接依赖必须有来源，引用ID必须存在，1～400字符的摘录必须是该来源的连续原文；允许VGA等短值。模型不再负责手工抄写原文。

声明资料不足返回空列表；伪造ID、改写摘录、未覆盖依赖或结构错误抛出ValueError，执行器阻断该步骤。只允许从检索后的真实文档提取，不使用HyDE假设文档。

INFO只记录依赖数和摘录数。原文一致性不证明事实一定正确或资料一定充分；模型还需判断限制、否定和冲突，最终回答继续核验引用。通过 `tests/check_multiquery_execution.py` dependency_checks 验证真摘录、编造内容和缺失证据。
