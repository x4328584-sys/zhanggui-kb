# hybrid_search

实现位置：`kb/milvus_client.py`。

## 输入

SDK客户端、collection_name、双路 reqs；output_fields 可显式覆盖。

## 输出

SDK嵌套结果 List[List[dict]]；pk/distance 在命中顶层，业务字段在 hit["entity"]。

## 流程

对配置的切片集合，未指定 output_fields 时使用 [pk,file_title,item_name,content]；主体集合保持原默认 item_name。显式参数不覆盖。继续按生效版本过滤。

## 日志

请求数量、权重、命中数量、开始完成耗时；SDK错误脱敏。

## 验证

客户端10组测试、真实3次混合检索默认字段检查。
