# integration main：运行入口与前置条件

代码：`tests/integration_md_img_split.py`。

这是需要真实服务的集成测试。项目原有单元/离线行为测试继续使用模拟外部服务，不依赖 .env。

前置条件：根目录 .env 已配置 MinIO 与视觉模型；测试 Markdown 存在且引用有效本地图片；能导入 `kb.import_process.node_md_img.node_md_img`。缺条件会失败退出，不以跳过当作通过。

默认测试 MD 是 `tests/fixtures/md_img_split.md`，包含说明书的一张真实截图及两次引用，用来检查去重和多章节切分。只调用一次图片摘要流程（服务重试可能增加请求次数）。

```powershell
python tests/integration_md_img_split.py --live
```

指定自己的测试文件：

```powershell
python tests/integration_md_img_split.py --live --md "你的原始文档.md" --log-level DEBUG
```

可使用 --env-file 指定环境文件，系统已有环境变量优先；--output-dir 指定输出目录，默认 outputs/integration。日志在其 logs 子目录，独立运行目录内保留 new.md、图片清单、chunks.json 及通过报告。

显式 --live 避免普通测试扫描意外产生模型调用和存储写入。退出码：通过为 0，前置条件或验证失败为 1，参数不合法为 2。

## 失败输出

入口接收命令行参数，运行失败返回 1。日志和标准错误流仅输出固定提示、异常类型、文件名及行号，不拼接异常正文。使用 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_integration_runner.py` 模拟值错误、导入错误、断言和运行时错误，逐类验证非零返回和脱敏。无须真实服务。
