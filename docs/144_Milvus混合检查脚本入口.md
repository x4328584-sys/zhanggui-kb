# Milvus混合检查脚本入口

对应：`tests/check_milvus_hybrid_live.py::main`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

命令行 --backup 指定已入库主体备份。

## 输出

成功退出码 0 并写 outputs/deployment/milvus_hybrid_<唯一编号>.json；失败退出码 1。

## 流程

入口读取项目 .env（override=False），配置独立日志，运行只读检查，保存不含凭据与原始向量的报告。失败只打印异常类型和日志提示，不生成成功报告。

## 日志

日志文件位置、检查步骤及报告路径。

## 验证

使用 .venv/Scripts/python.exe tests/check_milvus_hybrid_live.py --backup outputs/items_x04waj1y/chunks.json 实测通过。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

