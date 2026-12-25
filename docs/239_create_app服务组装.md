# create_app

实现：`kb/web/file_import_service.py`。

## 输入

可选WebConfig、graph_runner、archiver、query_runner、query_history_store用于测试；后两者分别是查询图异步执行和历史存储依赖。

## 输出

FastAPI app：原导入3个接口，以及页面/chat.html（兼容/query.html）、提交/query、推送/stream/{session_id}、GET/DELETE历史/history/{session_id}、健康/health；框架另提供/docs/openapi等标准路由。

## 流程

注册导入接口、独立TaskStore、导入推理锁，以及独立QueryService与查询router；CORS默认允许本地5500前端，凭据关闭，可.env配置来源，允许GET/POST/DELETE和Last-Event-ID续传头。同源页面无需跨域。模块导入只读取.env，不连接外部服务或加载BGE。关闭时取消并回收查询后台任务、关闭历史客户端，再关闭Milvus客户端。任务缓冲使用单worker内存管理；配置MongoDB后的历史持久保存。

## 日志

服务启动、查询骨架模式及关闭日志；查询任务日志不包含问题或答案。

## 验证

OpenAPI精确路由检查、CORS来源、依赖替身。原导入回归 tests/check_web_service.py，查询闭环 tests/check_query_web_service.py。
