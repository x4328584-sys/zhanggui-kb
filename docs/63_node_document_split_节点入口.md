# node_document_split：文档切分节点

从共享状态读取 markdown、source_path 和可选 file_title。正文为空或显式标题无效时报错。未传标题时用来源文件名（不含扩展名），处理 new.md 时建议通过 --file-title 提供真实文档标题。

调用构建函数得到切片、统计和警告，成功保存 JSON 后才返回 file_title、chunks、chunk_json_path、split_stats、split_warnings 字段更新。不会原地修改传入状态，也不改变已有正文、路径或图片结果。

函数用标准日志记录数量和字符统计；命令行入口另直接打印统计及警告。配置参数名为 settings，避免与 LangGraph 的 config 保留参数冲突。

没有 Embedding、向量数据库或 LLM 调用，切分无需新增 API 配置。


## 2026-10-09 关键日志补充

node_document_split 加入 @log_step；记录输入字符数、长度配置、标题来源、切片总数、最短/最长、超长/过短数量；长度相关提示使用 WARNING。共享状态字段与原文不变。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。
