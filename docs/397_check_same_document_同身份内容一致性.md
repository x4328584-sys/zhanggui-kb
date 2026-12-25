# _check_same_document：同身份内容一致性

实现：`app/query_process/agent/nodes/node_rrf.py`。

输入为具有相同融合身份的 target 与 candidate；无返回值，不修改输入。逐个比较 content、file_title、item_name、import_version，仅在两边都含有字段时比较。任一字段值不同抛出 ValueError。

缺少字段不视为冲突，后续跨路合并可补齐缺失字段。原始相似度、排名等来源字段可以不同，不能按正文一致性规则拒绝。该检查同时用于同路重复与跨路重复，避免使用任意一份冲突正文继续生成结果。

不输出冲突的字段值；失败由 weighted_rrf 统一日志记录异常类型、代码位置和耗时。

tests/check_rrf.py 验证同身份内容一致、缺少字段兼容、不同正文/标题/商品/版本拒绝，以及不同身份不误触发比较。
