# 项目协作约定

- 后续新增或修改工作流节点时，默认加入关键日志，无需用户再次提醒。
- 日志覆盖开始、关键分支、阶段进度、结果数量、输出位置、耗时和失败；耗时较长的等待应有状态变化及定期进度提示。
- INFO 供日常测试，DEBUG 记录细节，WARNING 记录可继续的问题，ERROR 记录失败。不要记录密钥、鉴权头、完整状态、正文、图片数据、模型响应或带签名的 URL；异常日志仅记录类型和代码位置。
- 节点共享 LangGraph 的 WorkflowState，通过返回局部更新合并，不原地修改传入状态。
- 每完成一个业务函数或逻辑关系，均在 docs/ 下新增或更新其独立 Markdown 说明，写明输入、输出、流程、日志及验证方式。
- 只实现用户要求的节点；远程业务通过 API 访问，不使用 SSH。
- 项目独立 Python 环境为 `.venv`，存在时优先使用 `.venv/Scripts/python.exe` 执行和验证，不将新依赖装入全局 Anaconda。

## 按需读取

- 动手前沿目标路径逐层读 `AGENTS.md`，跨目录取并集，包括 `docs/` 和 `tests/` 的规则。
- 涉及 `retrieval_results` 合并逻辑 → 必读 `kb/query_process/AGENTS.md`，包括只改根目录 `state.py` 的情况。
- 涉及入库、版本过滤、重导或旧图清理 → 必读 `kb/import_process/AGENTS.md`，含 `kb/milvus_*.py`、`reimport_chunks.py`、`app/tool/` 批处理及 `image_processing.py`。
- 涉及客户记忆或历史持久化（含 `kb/history.py`、`kb/web/`、`utils/mongo_history_utils.py`）→ 必读 `app/AGENTS.md`。涉及部署、恢复或签名 URL（含 `utils/image_url_utils.py`）→ 必读 `deploy/AGENTS.md`。
- 修改完成后依照 `.agents/skills/aicr/SKILL.md` 派未参与实现的独立子 Agent 只读审查补丁。缺少合规审查条件时如实标明未审查。
- 本地门禁用 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py`。日常可加 `--group core` 或 `--only check_state.py`，交付时写明实际范围。测试和审查分别报告。

## 风险与复核

- 禁止为凑通过而改 `tests/offline_checks.json` 分类、放宽 `tests/offline_guard.py`、删减有效断言或削弱规则。确需调整须说明原因、影响和替代验证。
- P0 涵盖版本发布与数据清理、客户隔离、数据库迁移、生产部署与恢复、门禁及审查保护。改动后须列明风险、验证范围及回滚方式，显式提醒人工复核。对生产数据或环境执行破坏性操作前须获得明确授权。
