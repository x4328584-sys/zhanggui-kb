# 迅饶网关与小米产品通讯配置说明：上传解析测试

测试日期：2026-10-09。

## 输入与执行方式

- 文件：`E:/BaiduNetdiskDownload/迅饶网关与小米产品通讯配置说明.pdf`
- 大小：1,379,631 字节。
- 入口：`python main.py "E:/BaiduNetdiskDownload/迅饶网关与小米产品通讯配置说明.pdf"`
- 经现有 LangGraph 的任务分发、PDF 解析节点，直接调用自部署 MinerU API；使用已有密钥、Basic 档位，未使用 SSH。
- 本次只运行现有代码并记录结果，没有新增函数、状态字段或后续节点。

## 结果

- 命令退出码：0。
- 任务编号：`job_7ded2b9fdab81bc3081d4bd3`。
- 任务及文件状态：`completed`，服务端返回解析页码 `1-13`。
- 引擎：MinerU 4.0.11。
- 服务端解析耗时：7,785 毫秒（约 7.8 秒，不含完整上传和下载耗时）。
- Markdown 正文：3,624 字符。
- Markdown 中引用图片：20 个，逐一检查对应本地文件均存在。
- 结果 ZIP：3,545,332 字节。

## 本地文件

- 正文：`outputs/pdf_jtc0tvo2/document/markdown.md`
- 图片：`outputs/pdf_jtc0tvo2/document/images/`
- 服务端任务记录：`outputs/pdf_jtc0tvo2/job.json`
- 下载结果包：`outputs/pdf_jtc0tvo2/result.zip`

## 检查范围与观察

已抽查正文开头，包含文档标题、目录、系统网络架构、米家 APP 设置等内容，并验证所有 Markdown 图片引用均能找到本地文件。目录部分点线、页码排版不够整齐，部分手机界面内容被转换为表格。

本次确认了上传、解析、轮询和结果下载链路成功，不代表已经逐页对照原 PDF 校对全部文字或图片内容。图片已保留，未执行后续图片理解节点。
