# normalize_item_entities：主体结果标准化

实现：`app/query_process/dialogue/alignment.py`。

## 输入与输出

输入读取结果、原始待对齐名 `query_name`、方式 `exact/alias/hybrid`；输出按主体去重后的列表。每项只含 entity_id、name、source、query_name、aliases、match_method、score_type；hybrid 另含 score。

## 流程

普通查询取顶层记录，hybrid 取 hit.entity。entity_id 来自服务端稳定 `item_id`，不是文档级 id；多个文档共享同一主体时合并，保留最佳得分并汇总别名。同一 item_id 出现不同标准名时明确报错。

服务端标准名须满足导入端规范，确认结果保留该名称，不用用户模糊词覆盖。exact/alias 再验证命中满足原过滤条件。hybrid 得分须有限且符合当前归一化加权范围；按分数降序、标识稳定排序。各 query_name 独立处理，避免多主体候选串线。

## 日志与验证

记录匹配方式、原始记录数、独立主体数，不输出主体名或分数。离线覆盖同主体跨文档去重、名称冲突、错误过滤命中、NaN/异常分数、返回服务器标准名与 query_name 保留。
