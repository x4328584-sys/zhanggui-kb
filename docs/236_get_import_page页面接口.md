# GET /import.html — get_import_page

实现：`kb/web/file_import_service.py`。

## 输入

无需参数。

## 输出

200 text/html；页面文件不存在404。

## 流程

使用固定项目路径返回kb/web/import.html，不接受用户指定任意路径。

## 日志

INFO页面访问，ERROR文件缺失。

## 验证

TestClient检查200与Content-Type；本地HTTP页面检查。
