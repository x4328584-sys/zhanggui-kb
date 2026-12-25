# read_markdown：Markdown 读取节点

对应 `nodes.py` 中 `read_markdown(state)`，由 StateGraph 注册。

分发后的状态包含 source_path 和 file_type。本节点检查 Markdown 文件，调用 read_markdown_text 读取正文，再返回三个字段更新：markdown、markdown_path、asset_base_dir。

- 不修改输入字典，也不返回 source_path、file_type；这两个字段由 LangGraph 自动保留。
- 保留 UTF-8 正文、换行和相对图片引用，兼容 BOM。
- 本节点不调用 MinerU 或网络。
- 只有正文检查成功后才返回更新；失败则抛出异常，图执行停止。
- 本节点结束后通过固定边进入 END。

文件读取辅助函数详见 `20_read_markdown_text_正文读取工具.md`。


## 2026-10-09 关键日志补充

read_markdown 加入 @log_step：记录开始、完成、失败及耗时；读取后记录字符数，不输出正文。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。
