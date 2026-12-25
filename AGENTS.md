# 项目协作约定

- 后续新增或修改工作流节点时，默认加入关键日志，无需用户再次提醒。
- 日志覆盖开始、关键分支、阶段进度、结果数量、输出位置、耗时和失败；耗时较长的等待应有状态变化及定期进度提示。
- INFO 供日常测试，DEBUG 记录细节，WARNING 记录可继续的问题，ERROR 记录失败。不要记录密钥、鉴权头、完整状态、正文、图片数据、模型响应或带签名的 URL；异常日志仅记录类型和代码位置。
- 节点共享 LangGraph 的 WorkflowState，通过返回局部更新合并，不原地修改传入状态。
- 每完成一个业务函数或逻辑关系，均在 docs/ 下新增或更新其独立 Markdown 说明，写明输入、输出、流程、日志及验证方式。
- 只实现用户要求的节点；远程业务通过 API 访问，不使用 SSH。
- 项目独立 Python 环境为 `.venv`，存在时优先使用 `.venv/Scripts/python.exe` 执行和验证，不将新依赖装入全局 Anaconda。

## 按需读取

- 动手前按目标路径逐层读规则，跨目录取并集。模块入口为 `app/AGENTS.md`、`kb/query_process/AGENTS.md`、`docs/AGENTS.md`、`tests/AGENTS.md`。
- 涉及 `retrieval_results` 合并逻辑 → 必读 `kb/query_process/AGENTS.md`，包括只改根目录 `state.py` 的情况。
- 修改完成后依照 `.agents/skills/aicr/SKILL.md` 派未参与实现的独立子 Agent 只读审查补丁。缺少合规审查条件时如实标明未审查。
- 本地门禁用 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py`。日常可加 `--group core` 或 `--only check_state.py`，交付时写明实际范围。测试和审查分别报告。
