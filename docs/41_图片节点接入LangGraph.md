# 图片节点接入与共享状态

新增 ImageResult 结构：sha256、summary、object_name、url。WorkflowState 按需新增 original_markdown_path、image_results、image_manifest_path、image_warnings；未添加切片、向量或问答字段。

`build_workflow` 接收可选 image_config。配置存在时，Markdown 读取和 PDF 解析分支均连接 process_images，再到 END；配置为空时维持原来的三个节点流程。限流器在构图时建立，在同一个编译图内共享。图和节点密钥通过闭包参数传递，不放入 state。

`run_initial_nodes` 将 image_config 转交构图函数，仍用 compile/invoke 返回最终共享状态；旧调用不需要改动。

`main` 新增 `--process-images`，显式开启时先检查可选依赖和全部配置，再执行图。默认不启用，因此 API 未配置时仍可单独完成 PDF 解析。成功后显示去重图片数及缺失图片、清理失败等警告。

每个被修改函数原说明同步更新，分别见 05、06、23；新增节点详见 40。
