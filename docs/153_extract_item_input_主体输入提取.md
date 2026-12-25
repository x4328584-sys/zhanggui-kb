# extract_item_input

代码：`kb/import_process/node_item_name_recognition.py`。

## 输入与输出

输入 ImportGraphState 字典，输出仅包含 task_id、file_title、chunks、source_path 的临时输入字典。source_path 存在时转为绝对 Path，不存在时为 None。

## 流程

校验字典与任务编号；标题非空且不超过 2048 UTF-8 字节；chunks 为非空列表，每片含非空 content、chunk_id，且标识不能重复。可选来源路径须为非空 str/Path，不要求文件当前存在。
chunks 暂以只读引用传递，回填另做深复制；不修改状态、不调用模型。入口、上下文和回填函数复用同一校验规则。

## 日志

DEBUG 仅记录切片数和是否有源路径，不输出任务编号或正文。失败抛固定错误，外层入口记录类型及位置。

## 验证

tests/check_item_entry.py 验证最小输入、必需字段缺失时零网络调用；check_items.py 覆盖空标题、空切片及重复 chunk_id。
