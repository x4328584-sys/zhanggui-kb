# _safe_image_url：图片与引用地址筛选

实现：`app/query_process/agent/nodes/node_answer_output.py`。

## 输入与输出

输入候选值及可选 require_suffix，返回清洗后的URL或None。不发网络请求，不读取文件，也不把磁盘路径自动发布到网页。

## 流程

只接受 HTTP/HTTPS 地址或 `/images/...` 一类站内根相对地址。拒绝协议相对地址、凭据、反斜杠、空白、控制符、非法端口及超过2048字符的地址。Markdown图片可使用无扩展名的合法图片端点；检查文档url直链时要求路径后缀为 jpg/jpeg/png/gif/webp/bmp/svg/avif。只对解码后的路径检查后缀，保留URL原有查询参数，不把签名部分写日志。

## 日志与验证

纯筛选函数不打印URL。父函数只记录图片数；前端及历史边界还有独立清洗。`tests/check_answer_output.py` 验证协议、文件路径、根相对地址和签名参数；`tests/check_answer_transport.py` 验证最终输出与前端边界。
