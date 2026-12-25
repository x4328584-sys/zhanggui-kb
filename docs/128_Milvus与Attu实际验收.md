# Milvus 与 Attu 实际验收

2026-10-10，用户云终端截图显示：etcd、独立数据库存储、Milvus、Attu四个容器均healthy，鉴权、匿名拒绝和Attu检查PASS，安装器输出SERVER INSTALLATION COMPLETE。Milvus/Attu镜像通过腾讯云内网镜像源下载成功，数据库存储复用项目本机MinIO镜像。

随后从本机运行 tests/check_milvus_live.py --write-test，真实验证：

- 公网Milvus REST正常，凭据有效，匿名请求被拒绝。
- PyMilvus连接成功，服务端版本2.6.17。
- 使用项目真实集合定义和upsert函数，在唯一临时集合写入1024维Dense和Sparse。
- 连续两次upsert后查询只有一条逻辑记录，Dense/Sparse各自IP检索均命中。
- 本次专用临时集合已清理，未删除用户已有集合。
- Attu公网页面 http://129.211.164.73:3000/ 实测HTTP200。

报告：outputs/deployment/milvus_live_fc2da5ca1cb24cd384014127a7fa8a17.json。

日志：outputs/deployment/logs/workflow_20261010_193631_6ffa21ed.log。

API：http://129.211.164.73:19530。登录资料存储在.local/milvus-login.txt；本文与日志不包含密码。此前“尚未安装/待配置”的验收记录描述当时状态，以本次验收为当前状态。

## 主体节点真实业务联调

同次运行既有说明书Markdown：读取→25个切片→qwen-flash主体识别→本机BGE-M3双向量→Milvus写入→JSON备份。识别主体“迅饶网关”，Dense1024维、Sparse11个非零项；集合zhanggui_items_bge_m3_v1，服务端确认写入1条文档主体记录，关联25个chunk_id，节点最终item_storage_status=stored。

这是主体记录向量入库，不是25个全文切片各自向量化。图片节点此次未重跑，复用既有PDF解析结果。

业务备份：outputs/items_x04waj1y/chunks.json。

业务日志：outputs/logs/workflow_20261010_193644_e541ed28.log。
