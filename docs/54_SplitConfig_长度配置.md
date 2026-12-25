# SplitConfig.__post_init__：切分长度配置

对应 kb/import_process/node_document_split.py。

默认 max_chars=1200、min_chars=200，单位是 Python 字符数，不是模型 token 数。初始化时要求两个值都是正整数、最小值不大于最大值，布尔值不当作整数接受。

最大长度是尽量遵守的目标。完整句子、代码块、表格或图片引用本身过长时，保留整体并标记 oversized，不按字符强行截断。短片段不跨不同标题合并。
