# parse_pdf：节点 2 PDF 结构化解析

对应 `nodes.py` 中 `parse_pdf`。默认档位已改为 **basic**，适配已部署的 CPU 服务器。

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| state | 必填 | 共享 WorkflowState，source_path 为本地 PDF 路径 |
| output_dir | outputs | 本机解析结果目录 |
| mineru_executable | mineru-kit | 本地引擎程序名称或路径 |
| timeout_seconds | 1800 | 远程任务等待秒数；本地模式则为进程等待秒数 |
| tier | basic | 仅接受 basic 或 standard |
| api_url | None | 配置后调用自部署 V1 API |
| api_key | 空字符串 | 服务 API Key，不写入结果 |

## 流程

1. 检查 PDF 路径、文件头、超时和档位。
2. 有 API 地址：调用 `parse_remote_pdf`，下载正文及资源到本机。
3. 无 API 地址：查找本地 `mineru-kit`，在独立目录执行整份文档转换。
4. 检查 Markdown 为有效、非空的 UTF-8 正文。
5. 返回 markdown、markdown_path、asset_base_dir 三个字段更新，由 LangGraph 合并到共享状态。

远程与本地分支均不修改输入字典，也不返回整个状态。原始 source_path 和 pdf 类型由框架保留。读取产物使用 `read_markdown_text` 工具；失败时不返回字段更新。服务配置由构图时绑定，API Key 不进入共享状态。完成后通过固定边进入 END。

远程失败不静默转成本地运行，也不自动降级。输出隔离，不修改原 PDF。

## 错误与产物

- 远程：独立目录中的 `job.json`、`result.zip` 和 `document/`。
- 本地：独立目录中的 `document.md`、`mineru.log` 及引擎生成的资源。
- 远程超时保留任务编号，不自动取消服务端任务。
- 本地超时不保证第三方引擎所有后代进程都同步退出。
- 错误直接抛出，不包装成成功。

真实联调证据及 OCR 限制见 `19_部署与真实验收结果.md`。节点不做后续图片理解或语义切片。


## 2026-10-09 关键日志补充

parse_pdf 加入 @log_step：记录解析模式、档位、等待上限、本地引擎日志位置或 API 返回结果位置、字符数。异常由包装器记录类型、代码位置与耗时。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。

## 本地引擎日志

本地解析接收 PDF、输出目录和超时。进程的标准输出和错误流直接丢弃，启动异常正文不传给调用方。每次运行的 `mineru.log` 只写引擎阶段、退出码和毫秒耗时，启动失败或超时没有退出码时写 `none`。摘要写入失败只记警告类型和位置，保留原始退出分类。引擎退出成功后仍须检查 Markdown 才能返回局部状态。

执行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_nodes.py`。合成子进程向双流写入标记，验证启动失败、超时、非零退出和成功均不写原始标记。未调用真实 MinerU。
