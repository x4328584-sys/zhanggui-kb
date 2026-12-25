# run_checks

实现：`tests/check_web_service.py`。

## 输入

独立临时目录、真实FastAPI/TestClient/StateGraph；远程服务替身。

## 输出

5组PASS；失败退出非零。

## 流程

覆盖路由契约、同名文件、校验/CORS、MinIO失败、后台轮询不阻塞、任务失败隔离、真实图与v3主键回填及检索验收。日志关闭后清理临时目录。

## 日志

保留脱敏业务日志并断言无正文/秘密；最终输出用例结果。

## 验证

运行 .venv/Scripts/python.exe -X utf8 tests/check_web_service.py。
