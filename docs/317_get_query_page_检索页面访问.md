# get_query_page

位置：`app/query_process/api/query_service.py`。

输入：GET /chat.html 或兼容 /query.html。

输出：同一 query.html，text/html。

流程：检查文件，返回 FileResponse，禁用缓存。页面访问不执行检索。

日志与验证：INFO 返回页面。验证两路径 200 与旧导入入口可用。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
