# 主图离线测试

文件：tests/check_main_graph.py。输入：临时PDF/Markdown样本、模拟外部服务；输出：4组PASS及运行日志。

run_checks 使用真实StateGraph、Markdown读取、文档切分、版本入库和本地SQLite，模拟PDF解析、图片服务和主体模型，Milvus使用MemoryClient。检查两条分支6个节点、AutoID与共享状态合并、强一致回读、混合检索、成功报告和原始文件/输入不变。识别兜底、向量partial和错误版本必须拒绝完整PASS。

recognize_fixture 输入切分结果，调用真实build_item_update，输出带确定性1024维Dense/Sparse的切片及模拟成功状态，不访问大模型。

异常测试在图片阶段注入错误，必须保存已完成的2个节点、FAIL状态且不继续主体节点；原始异常消息不得出现在日志和报告。覆盖Windows CRLF文件：按newline=""读取核验，避免通用换行转换导致误报。测试清理前关闭日志句柄，避免Windows文件占用。

运行：`.venv/Scripts/python.exe -X utf8 tests/check_main_graph.py`。真实API验证通过main_graph.py另行执行，不把模拟测试描述成真实服务成功。

另测CLI缺配置：退出码1、保存failed_stage=configuration的FAIL报告，日志只报告缺少的配置名，不输出配置值。
