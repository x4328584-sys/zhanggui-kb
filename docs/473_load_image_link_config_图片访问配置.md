# 图片访问配置 load_image_link_config

位置：`utils/image_url_utils.py`。输入环境变量映射（默认进程环境），输出不可变 `ImageLinkConfig`；没有配置端点或桶时返回 `None`。

独立读取 MinIO 的端点、桶、图片前缀、访问模式、凭据、区域和有效期，不依赖视觉模型配置。`MINIO_LEGACY_PUBLIC_BASE_URLS` 用逗号分隔明确允许迁移的旧桶地址，例如 `http://旧服务器:9000/zhanggui-images`。管理员在服务器地址变化后更新当前端点，并将原桶地址加入此字段。

内部 `_parse_base` 校验 HTTP(S)、主机、端口和路径边界，拒绝用户凭据、查询串、fragment、控制符和点段。模式仅允许 public/presigned，有效期为1至7天；显式有效 region 保证签名不查远程桶区域。配置对象的凭据字段不参与 repr。

日志：刷新入口记录配置失败的异常类型及位置，不打印配置值。验证：`tests/check_image_url_refresh.py` 覆盖正确、未配置和异常配置；不需要网络或真实凭据。
