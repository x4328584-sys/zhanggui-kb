# 校验Milvus返回数量

对应：`_validate_limit`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

limit 或 topk。

## 输出

返回校验后的整数；非法输入抛 ValueError。

## 流程

只接受 Python int，范围 1～16384；bool 虽是 int 的子类也拒绝。单路候选数量与最终返回数量分别校验。

## 日志

由外层 @log_step 记录失败类型与位置。

## 验证

离线测试拒绝 limit=0、False；有效默认值和 topk 映射通过。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

