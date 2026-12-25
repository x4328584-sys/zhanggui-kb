# create_app.lifespan / __main__

实现：`kb/web/file_import_service.py`。

## 输入

项目.env和可选WEB_PORT（默认8000）。

## 输出

启动本地127.0.0.1服务；关闭时释放全局Milvus客户端。

## 流程

启动统一日志一次，避免每个任务重配logger；内存任务表必须单worker。uvicorn入口不要加workers或reload来执行长期任务，重启不自动恢复任务。

## 日志

启动、关闭、日志位置和连接关闭日志。

## 验证

TestClient上下文启动关闭；本地Uvicorn HTTP测试。
