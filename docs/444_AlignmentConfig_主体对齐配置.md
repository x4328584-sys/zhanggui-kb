# AlignmentConfig 与 load_alignment_config：主体对齐参数

实现：`app/query_process/dialogue/alignment.py`。

## 输入与输出

不可变 `AlignmentConfig(min_score=0.78, min_margin=0.08)`；两个参数必须为 0～1 的有限数，拒绝 bool。`load_alignment_config()` 返回 `(ItemRecognitionConfig, AlignmentConfig)`。

## 流程

读取根 `.env`，保持进程环境优先。阈值来自 `INTENT_ITEM_MIN_SCORE` / `INTENT_ITEM_MIN_MARGIN`；其余复用已有 BGE-M3 和 Milvus 主体集合配置。要求 BGE 后端、模型路径和 Milvus 地址已配置，不替换连接超时，避免同一客户端单例出现配置身份冲突。

0.78/0.08 是保守默认值，应由真实商品别名/型号验证集校准。它们作用于归一化加权后的混合检索得分，**不是概率或意图置信度**；缺配置/非法参数明确报错，不擅自换模型或集合。

## 日志与验证

仅记录阈值和 TopK，不记录 URI/token 或完整配置。mock 验证非法范围、NaN、bool，其他对齐测试注入固定设置，从而不访问真实环境。整个工具没有远程写入步骤。
