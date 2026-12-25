# Attu 客户端连接验收与登录

2026-10-10，用户请求部署可视化客户端并测试连接。复用已经安装且healthy的zhanggui-attu容器：Attu2.6.3、Milvus2.6.17。未执行截图里的docker rm -f，也未降级为Attu2.4.0；客户端使用3000端口，8000继续由MinerU使用。

## 实际连接验证

从当前Attu前端发布资源确认实际接口及参数格式，使用本项目已有凭据调用：

1. POST /api/v1/milvus/connect，目标milvus:19530、数据库default、root凭据，返回HTTP200及有效clientId。
2. 请求头带本次milvus-client-id，GET /api/v1/collections/names，返回HTTP200，集合列表含zhanggui_items_bge_m3_v1。
3. POST /api/v1/milvus/disconnect返回HTTP200，关闭本次测试连接，未保存浏览器密码、未更改数据。

同时执行tests/check_milvus_live.py，只读验证Milvus REST鉴权、匿名拒绝、PyMilvus连接，结果PASS。报告：outputs/deployment/milvus_live_65701adc3dc34a7b9fcefb671e14067d.json；日志：outputs/deployment/logs/workflow_20261010_194021_ebfb4db4.log。

API测试不打印密码或clientId，仅显示状态和集合名。连接接口成功且能读取集合，说明不是单纯的首页HTTP200，而是Attu服务端已经成功连接Milvus。

## 浏览器登录

- 网页地址：http://129.211.164.73:3000。
- Milvus Address：milvus:19530（由服务器上的Attu容器解析）。
- Username：root。
- Password：本机.local/milvus-login.txt中的密码。
- Database：default。
- SSL：关闭，与当前部署一致。

填写后点击Connect，应能看到zhanggui_items_bge_m3_v1。当前数据库启用了鉴权，不能照截图留空账号密码。

浏览器已创建Attu标签页并处于/#/connect；自动读取页面连续超时，未完成浏览器表单登录，也没有宣称进入了可视化控制台。上述连接验收通过实际Attu API完成，用户可按此说明自行登录。
