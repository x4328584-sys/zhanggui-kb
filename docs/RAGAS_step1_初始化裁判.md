# Step 1  初始化 RAGAS 裁判

入口为 `kb.eval.judge.step_1_init_eval_components()`。返回 `(llm, embeddings, metrics)`。每次调用都会建立独立的五项指标实例。此步骤不向裁判发送请求，不加载 BGE 权重。

裁判按字段读取进程环境和项目根目录的 `.env`。进程中已有的变量优先。`EVAL_LLM_BASE_URL`、`EVAL_LLM_API_KEY`、`EVAL_LLM_MODEL` 分别回退到 `OPENAI_API_BASE`、`OPENAI_API_KEY`、`LLM_DEFAULT_MODEL`。两处都没有设置模型名时采用 `qwen-plus`。服务地址必须是无凭据、无查询参数的 HTTP 或 HTTPS 地址。

`ChatOpenAI` 使用指定的兼容接口和 Chat Completions 协议。裁判由 `LangchainLLMWrapper` 封装。评估进程关闭 RAGAS 遥测、Hugging Face 遥测及 LangSmith 追踪。INFO 日志记录开始、完成、指标数和耗时，不输出服务地址和密钥。异常仅保留类型和代码位置。

## 依赖和离线验证

本项目的 `.venv` 由 uv 创建。已验证的组合见 `requirements-eval.txt`。RAGAS 0.2.15 仍导入旧的 ChatVertexAI 模块，因此固定 `langchain-community==0.4.1`。当前查询环境使用 `langchain-core==1.6.9`。在项目根目录执行以下命令，可在安装前锁住已装版本。环境没有 pip 时也可使用。

```powershell
uv pip freeze --python .venv/Scripts/python.exe > "$env:TEMP/zkb-eval-constraints.txt"
uv pip install --python .venv/Scripts/python.exe -c "$env:TEMP/zkb-eval-constraints.txt" -r requirements-eval.txt
uv pip check --python .venv/Scripts/python.exe
.venv/Scripts/python.exe -X utf8 -m unittest discover -s tests -p test_ragas_judge.py -v
```

测试仅使用合成文本、内存 HTTP 传输和固定向量，不访问模型服务。
