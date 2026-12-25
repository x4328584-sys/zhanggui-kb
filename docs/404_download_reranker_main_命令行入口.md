# download_reranker.main：命令行入口与配置读取

实现：`app/tool/download_reranker.py`，可直接运行。

## 输入与输出

输入为命令行参数及根目录 `.env`：

| 参数 | 作用 |
| --- | --- |
| `--model-dir` | 指定模型保存目录，优先于环境配置 |
| `RERANKER_MODEL_PATH` | 未传目录参数时读取的环境变量 |
| `--smoke-test` | 下载及完整性校验后执行纯本地打分验证 |

目录最终回退值为 `models/bge-reranker-v2-m3`。相对路径始终相对于项目根目录，和当前命令执行目录无关。`.env` 通过 `override=False` 加载，已有进程环境变量优先于 `.env`。

成功时打印模型绝对路径并返回退出码 0。失败时打印简短提示，具体异常类型和代码位置写入日志，进程退出码为 1。参数格式错误由命令行参数解析器处理。

## 流程

直接运行脚本时先初始化 `outputs/reranker-download` 下的日志，然后读取配置，解析目标目录，调用 `download_reranker`。显式提供 `--smoke-test` 时再调用 `verify_reranker_inference`，并保存 JSON 报告。导入模块时不自动下载或加载模型。

本次项目 `.env` 已配置本机模型目录；`.env.example` 使用相对路径示例。工具在运行时读取配置，不自动改写 `.env`，也不改动其他服务连接参数。

## 日志与验证

记录入口开始、下载步骤、可选验证、报告位置及结束耗时。长步骤每 15 秒有状态提示；不打印环境变量全集、凭据或业务正文。

```powershell
.\.venv\Scripts\python.exe -X utf8 app/tool/download_reranker.py --help
.\.venv\Scripts\python.exe -X utf8 app/tool/download_reranker.py --smoke-test
```

成功后检查退出码、模型目录、`download_manifest.json` 和 `outputs/reranker-download/inference_check.json`。相关独立说明见 400—403；`node_rerank` 的完整业务逻辑不属于本次入口工具实现范围。
