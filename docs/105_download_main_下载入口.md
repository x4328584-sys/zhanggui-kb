# download main：下载入口

代码：download_bge.py。从项目.env读取 BGE_M3_MODEL_PATH，也可用 --model-dir 指定目录；默认 models/bge-m3。初始化日志到 outputs/model-download/logs，调用下载函数并打印结果路径。

```powershell
.venv/Scripts/python.exe download_bge.py
```

只执行模型下载，不改写已有API密钥，不部署Milvus。models目录已忽略提交。
