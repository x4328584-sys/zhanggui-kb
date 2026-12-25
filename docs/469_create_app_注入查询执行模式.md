# create_app：注入查询执行模式

位置：`kb/web/file_import_service.py`。新增可选 `query_execution_mode` 参数，原样交给 QueryService 的 execution_mode。未显式指定时使用服务端环境配置及默认 live。

此注入点用于离线测试稳定选择 stub，避免服务默认切换为 live 后误调用模型或远程数据库。页面、上传、SSE 和历史接口仍共用原 FastAPI 应用，查询模式不影响文件导入的工作流配置。

启动日志使用 QueryService 的实际模式，避免固定显示骨架模式。验证：现有 `check_query_api_core.py`、`check_query_web_service.py`、`check_query_history.py` 和 `check_query_sse_transport.py` 显式隔离模式并继续检查原接口契约。远程专用测试只更新参数，不在本次执行。
