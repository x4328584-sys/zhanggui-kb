# upload_image_asset：上传图片并生成 URL

输入客户端、配置、图片及本次运行前缀。对象名格式为：`业务前缀/文档标识/本次运行UUID/内容SHA256.扩展名`。

使用 SDK put_object 上传已校验的图片字节，显式传入长度和 MIME；成功后返回哈希、摘要、对象名、访问 URL。批量阶段对去重后的图片顺序调用此函数，避免突发上传。

MINIO_URL_MODE=public 时，URL 按 MINIO_PUBLIC_BASE_URL 加对象名拼接并编码；该前缀应已配置读取权限或代理路由。MINIO_URL_MODE=presigned 时，调用 SDK 生成默认 7 天有效的读取链接，保持桶私有。本次自部署采用 presigned；过期后需重新生成链接或对原始 Markdown 再运行节点。

两种模式均不会修改桶权限。签名链接本身包含限时访问授权，不等同于公开无鉴权地址，不应当作永久链接。状态中不会保存 MinIO Secret Key，但生成的 URL 会包含协议规定的访问签名。

SDK 依据：[MinIO Python API](https://github.com/minio/minio-py/blob/7.2.20/docs/API.md)。
