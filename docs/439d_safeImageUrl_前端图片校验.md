# safeImageUrl：前端图片校验

位置：`kb/web/query.html`。输入单个图片链接，输出安全 HTTP(S) 绝对地址或 null。根相对路径按当前站点展开；拒绝协议相对路径、反斜杠、控制字符、非 HTTP(S) 和 URL 凭据。

renderSources 通过此函数创建图片 DOM；设置 lazy loading、no-referrer 与链接 noopener/noreferrer。没有远程内容拼接 innerHTML，也不输出 URL 日志。验证：后端对应边界离线测试与页面代码契约检查；实际图片展示还依赖链接可访问。
