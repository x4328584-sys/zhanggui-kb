# 201_build_main_graph_完整主图

输入：输出目录、图片/主体/切分配置、MinerU API配置。输出：编译完成的CompiledStateGraph。

流程：复用workflow.build_workflow，启用全部现有节点，保持原有PDF/Markdown条件分支。不是重新定义一套共享状态或重复实现节点。

日志：开始、编译完成、耗时和失败。验证：主图离线两个输入分支、真实PDF完整调用。
