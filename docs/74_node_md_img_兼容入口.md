# node_md_img：图片节点兼容入口

导入方式：`from kb.import_process.node_md_img import node_md_img`。

这是 `image_processing.process_images` 的别名，输入仍是 WorkflowState 和关键字参数 settings（ImageConfig）、可选 limiter，返回局部状态更新。沿用原节点日志，无需复制业务逻辑或增加第二套实现。

build_workflow 已从这个入口注册图片函数；图中的节点名称保留 process_images，已有调用、事件顺序和日志保持兼容。集成测试验证两个入口指向同一个函数。
