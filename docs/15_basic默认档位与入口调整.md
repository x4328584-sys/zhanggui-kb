# 默认档位由 standard 改为 basic

本说明记录现有 `parse_pdf`、`run_initial_nodes` 和 `main` 函数的修改；原说明文件将同步更新。

## parse_pdf

- 默认档位变为 `basic`，等待时间从 600 秒改为 1800 秒。
- 新增 `tier`、`api_url`、`api_key` 参数。
- 配置 `api_url` 时走 V1 API，正文和图片资源下载回本机；无需本机安装 MinerU。
- 未配置地址时继续使用本地 `mineru-kit`，命令的 `--tier` 改为传入值。
- 只接受 `basic` 或 `standard`，不自动降级。服务器仅部署 Basic 时显式请求 Standard 会报错。

## run_initial_nodes

向 PDF 分支传递上述参数；Markdown 分支仍直接读取，不联网也不依赖解析引擎。

## main

- 从项目根目录 `.env` 读取服务器配置，已有系统环境变量优先。
- `--tier` 可覆盖档位，`--api-url` 可覆盖服务地址。
- `--local` 明确使用本地程序。
- 密钥通过 `MINERU_API_KEY` 获取，不作为命令行参数打印。

示例：`python main.py "资料/手册.pdf"` 使用本项目已配置的服务器；`python main.py "资料/手册.pdf" --local --tier basic` 使用本地引擎。

Basic 使用 CPU 小模型完成 OCR、公式和表格解析，与 Standard 的视觉大模型方案不同。应以实际文档效果验收，不能把档位变更理解为质量完全相同。
