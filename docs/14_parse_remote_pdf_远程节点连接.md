# parse_remote_pdf：连接服务器端 PDF 解析

对应 `mineru_api.py` 中的 `parse_remote_pdf`。

输入：已验证的 PDF 路径、输出目录、API 地址、密钥、档位与等待时间。输出：本机的 Markdown 绝对路径。

逻辑：`upload_pdf → 提交单文件解析任务 → wait_for_job → download_result`。

- 默认 `basic`，请求全部页，申请包含图片资源的 ZIP。
- 每次调用创建独立的 `outputs/pdf_随机标识` 目录，不覆盖旧结果。
- 请求会话不使用系统代理和隐式账户配置，直接向指定的 MinerU API 发起请求。
- API Key 仅放在 HTTP 鉴权头中，不写入任务状态或解析文件。
- 只有单个文件完整成功且 ZIP 可用才返回，不把 HTTP 200 当成解析成功。
- 本函数属于 HTTP 适配工具，不是独立工作流节点。上层 `parse_pdf` 调用 `read_markdown_text` 检查正文，再返回字段更新，由 LangGraph 合并；适配工具不创建或修改工作流状态。

适用的是本次部署的 MinerU 4.0.11 自部署 V1 API；未实现云服务、多文件批量任务或后续 RAG 节点。


## 2026-10-09 关键日志补充

parse_remote_pdf 加入 @log_step，串联上传、任务提交、等待和下载阶段；不输出 API 密钥、请求响应内容或请求 URL。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。
