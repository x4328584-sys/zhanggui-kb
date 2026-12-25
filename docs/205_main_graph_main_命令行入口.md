# 205_main_graph_main_命令行入口

输入：PDF/MD路径、可选输出目录/超时/切片参数。输出：退出码、独立运行目录、日志和报告。

流程：读取项目.env，预检主体和图片必要配置，创建outputs/main_graph_*目录；调用真实主图及结果验收，finally关闭全局Milvus连接。模块导入本身不联网，不在顶层创建图或加载模型。

日志：默认INFO，可--log-level DEBUG；日志不打印配置。测试真实执行会调用MinerU/视觉与文本模型、上传图片、生成向量、发布Milvus新版本，需要现有服务运行。

运行：`.venv/Scripts/python.exe -X utf8 main_graph.py "E:/BaiduNetdiskDownload/迅饶网关与小米产品通讯配置说明.pdf"`。已有main.py可选节点模式保持不变。
