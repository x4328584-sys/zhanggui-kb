# MinerU API 直连配置与连接逻辑

## 本次调整

- 根目录 `.env` 的 `MINERU_API_URL` 改为 `http://118.195.139.112:8000`，原有 `MINERU_API_KEY` 保留。
- 删除隧道启动脚本，程序不再依赖本机 18000 端口。
- `deploy/compose.yaml` 的端口映射改为 `0.0.0.0:8000:8000`，容器、模型、CPU Basic 档位及 API 鉴权不变。
- `api_request` 的网络错误提示改为检查 API 地址、服务状态和端口规则，函数说明见 `10_api_request_HTTP请求.md`。
- LangGraph 仍执行任务分发，再按条件进入 Markdown 读取或 PDF 解析。没有新增后续业务节点和状态字段。

## API 调用顺序

PDF 节点通过 `requests` 上传文件 → 创建 `/v1/parse/jobs` 任务 → 轮询任务状态 → 下载结果 ZIP → 返回 Markdown 正文、路径和资源目录，由 LangGraph 合并入共享状态。

此流程使用自部署 MinerU V1 API，不需要服务器登录密码。API Key 已有，不需要重新提供。

## 服务器端操作（已由用户在云控制台执行，无需重复）

最初仅修改了本地项目文件，公网 API 连接失败。随后用户已通过云控制台完成以下操作；现已通过公网健康检查和真实 PDF 解析，详见 `26_MinerU_API直连验收.md`。

在腾讯云控制台选中 `118.195.139.112` 对应实例，通过控制台执行命令功能或浏览器登录服务器，在终端复制下面命令。服务重建会中断正在运行的解析任务，请在没有任务时执行。

```bash
set -eu
cd /home/ubuntu/zhanggui-mineru
# 备份当前配置；保留原有模型、数据目录和密钥。
sudo cp -p compose.yaml "compose.yaml.before-direct-api.$(date +%Y%m%d%H%M%S).bak"
sudo sed -i 's/127\.0\.0\.1:8000:8000/0.0.0.0:8000:8000/g' compose.yaml
sudo grep -F '0.0.0.0:8000:8000' compose.yaml
sudo docker compose up -d --no-build mineru
sudo docker compose ps
```

这段逻辑只修改发布端口并应用已有镜像，不重新安装 MinerU，不重新下载模型，不修改 `.env`。

如果调用端无法访问，可检查实例关联的云安全组入站规则：TCP 8000，来源建议填写本机公网 IP `/32`。当前本机已能访问，不需要为了本次验收重复添加规则。没有读取云安全组，因此不对当前放行来源范围作判断。

当前地址使用 HTTP，内容和令牌不会被传输加密；若部署 HTTPS 入口，将 `MINERU_API_URL` 改为该 HTTPS 地址即可。

## 验收

服务器调整后，在本机项目目录运行：

```powershell
Invoke-RestMethod -Uri "http://118.195.139.112:8000/v1/health" -TimeoutSec 10
python main.py output/pdf/mineru_smoke.pdf
```

健康检查仅验证连通性；真实 PDF 解析成功才说明上传、鉴权、任务执行和结果下载全链路可用。不要把旧隧道下的成功结果当成本次直连验收。

## 本次验证记录（2026-10-09）

- `tests/check_nodes.py`：7 组通过。
- `tests/check_api.py`：5 组通过，包含模拟 HTTP 上传、任务执行、结果下载及鉴权检查。
- `tests/check_state.py`：7 组通过，使用真实 LangGraph 编译执行。
- 已核对根目录 `.env` 的地址更新成功，API Key 与更新前一致，未输出密钥。
- 已核对旧 PID 对应进程确为本项目的隧道并停止，删除了过期 PID 文件。
- 初次直接访问公网 `/v1/health` 返回 `ConnectionError`；用户调整后返回 200，真实 PDF 解析成功。最终验收记录见 `26_MinerU_API直连验收.md`。
