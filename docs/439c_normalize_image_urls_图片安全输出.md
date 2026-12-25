# normalize_image_urls：图片安全输出

位置：`kb/web/answer_payload.py`。输入新图片字符串列表或旧 images 对象列表，输出最多 50 个去重链接。过滤空值、控制字符、反斜杠、超过 8192 字符链接、协议相对地址、userinfo 凭据、无效端口；只保留 HTTP(S) 或根相对路径。

函数不访问或下载图片，不打印可能带签名的 URL；调用者记录数量。runner、服务和历史共享此边界。验证：`tests/check_answer_transport.py` 的图片协议、旧格式兼容、去重及根路径场景。
