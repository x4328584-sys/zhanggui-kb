# check_connection：Milvus 联通与向量测试

输入当前 ItemRecognitionConfig 和 write_test 布尔值，返回不含凭据的报告。检查真实 REST 鉴权、匿名拒绝以及 PyMilvus 连接。默认只读，不访问文档正文。

write_test=True 时生成本次唯一临时集合名，确认不存在后调用项目实际 upsert_item_record 两次，再用 SDK 查询检查只有一条逻辑记录，并分别使用1024维 Dense和Sparse执行IP检索。finally仅清理本次生成的临时集合，不操作用户已有集合。

日志覆盖开始、集合创建/校验、回执、临时集合清理、耗时和异常类型/位置，不记录token。没有真实服务时明确失败；不会产生成功报告。当前测试面向本项目BGE1024维+IP后端。

写入模式启动前显式校验后端和维度，避免把此探针用于其他API模型的集合。SDK版本查询也在客户端finally关闭保护范围内。
