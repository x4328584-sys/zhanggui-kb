# verify_api：服务器本机接口验证

输入 root token。通过回环 HTTP POST collections/list，要求鉴权请求 code=0 且 data 为列表；同一接口去掉鉴权必须返回401/403或明确的认证错误业务码。最后检查 Attu 页面 HTTP200。

不打印 token、响应体、集合内容；成功输出固定 PASS，异常由顶层输出类型和位置。该检查只代表服务器内部可用，不能证明公网安全组已放通。tests/check_milvus_deploy.py 模拟成功、匿名未拒绝等分支，真实执行发生在容器健康后。
