# Milvus 联调 main 入口

tests/check_milvus_live.py 读取根 .env，配置 outputs/deployment 日志；默认只读连接测试，传 --write-test 才创建独立临时集合验证写入与搜索。

```powershell
.venv/Scripts/python.exe tests/check_milvus_live.py --write-test
```

成功保存唯一命名的 milvus_live_*.json 并返回0；失败只显示错误类型与日志提示，返回1，不生成PASS报告。需要服务器已完成安装且公网19530放通，不能在仅生成安装包后宣称联调通过。
