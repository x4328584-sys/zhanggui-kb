# main：运行入口

当前核心入库异常会转成 ValueError，由 main 既有异常分支报告失败退出；不会打印成功结果。成功时显示 AutoID 入库统计和最终备份，里面的 chunks 已回填自增 ID。删除同名旧数据数量及新片数见状态/日志。最新流程见文档 176、186。

独立入库节点执行后，CLI 输出 milvus_import_status、chunk_cleanup_status、milvus_import_result_path 以及入库警告，以区分“新片确认写入”和“整个文件替换完成”。不打印正文或向量。状态来自最终图合并，验证见文档 179。

存在 chunk_storage_stats 时新增切片入库状态、确认数/总数、失败数及跳过数输出。只显示统计，不输出正文、向量或凭据；数据来自节点返回的局部状态，字段说明见文档 169。

当节点返回 `chunk_embedding_stats` 时，控制台新增显示切片向量状态、成功数/总数、失败数，便于区分主体记录入库结果与逐片编码结果。不输出正文或向量；没有该统计时沿用原输出。数据来自节点局部更新，相关状态与验证见文档 161、164。

对应 `main.py` 中 `main()` 和底部入口判断。

1. 读取项目根 `.env`，不覆盖系统环境变量。
2. 收集文件路径、输出目录、档位、超时及 API 地址。
3. 创建 WorkflowState 初始字典，传给 workflow.py 的 run_initial_nodes，经 compile/invoke 执行图。入口读取 result["markdown"] 等最终字段；API Key 作为配置单独传递，不放入状态或打印。
4. 成功打印原始来源、类型、Markdown 位置、资源目录和字符数，退出码 0。
5. 文件、配置、编码、网络或解析错误显示“处理失败”，退出码 1；参数用错为 2。

默认 Basic，等待 1800 秒。当前 `.env` 指向服务器 API `http://118.195.139.112:8000`，入口不建立 SSH 连接。端口开通步骤见 `25_MinerU_API直连配置.md`。

新增 `--process-images` 开关：启用时先加载图片节点依赖并一次检查所有视觉模型与 MinIO 配置，缺配置会在解析或上传 PDF 之前失败；配置有效后追加图片节点。成功打印去重图片数和警告。默认不开启，不影响既有 PDF/Markdown 命令。

新增 `--split-document` 启用下一个文档切分节点。可用 `--chunk-size`、`--chunk-min-size` 设置目标字符长度，以 `--file-title` 提供文档标题；长度在执行图之前验证。成功打印切片数量、最短最长字符数、JSON 路径和无法满足长度目标的提示。两项节点开关可同时使用，先图片后切分。

```powershell
python main.py "资料/制度.md"
python main.py "资料/手册.pdf" --timeout 1800
python main.py "资料/手册.pdf" --local --tier basic
```

`--local` 忽略配置中的服务器地址，此时需要本机安装引擎。`--tier standard` 必须由目标服务支持，当前 CPU 服务会明确拒绝。

导入本文件不会自动解析。命令行入口依赖 `requirements.txt`，没有 Web 服务或界面。

图片处理另需 `python -m pip install -r requirements-images.txt`。配置完成后可运行 `python main.py "outputs/pdf_jtc0tvo2/document/markdown.md" --process-images`，直接使用已经解析的文档，避免再次上传 PDF。


## 2026-10-09 关键日志补充

新增 --log-level（默认 INFO）与 --log-file 参数。业务配置和执行前调用 configure_logging，打印日志路径；默认终端和独立 UTF-8 文件同时记录。原执行参数及结果输出保持兼容。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。


## 2026-10-09 主体识别节点接入

新增可选主体识别阶段，接在文档切分之后。图入口增加 item_config；命令行 --recognize-item 自动启用切分。状态增加主体名称/别名、主体和文档ID、向量信息、识别来源、存储状态、待补配置和结果路径。只返回局部字段更新，不修改输入。详见98号状态说明和102号使用说明。
