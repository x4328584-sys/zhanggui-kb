# build_item_context

代码：`kb/import_process/node_item_name_recognition.py`。

输入共享状态及配置，输出压缩后的上下文文本。通过 extract_item_input 校验 task_id、file_title、非空 chunks、有效且唯一 chunk_id 及可选 source_path。读取前K片（默认3），解析Markdown保留正文和图片Alt、去掉链接地址和HTML标签，限制正文上下文默认6000字符。日志记录片数和字符数，不输出原文或签名URL。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
