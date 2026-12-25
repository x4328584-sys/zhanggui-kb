# 评估答案的数字引用清理

`kb.eval.pipeline.strip_citations_for_eval(answer)` 接收最终答案字符串，返回去掉 `[1]`、`[12]` 等数字方括号引用并清除首尾空白后的字符串。相邻引用逐个清除，其他括号、普通数字及正文保持原样。评估使用这个副本，原始图输出与线上引用逻辑不变。图片由工作流另行返回，不参与这一处理。

这是纯文本变换，不记录输入和输出。调用方在 Step 3 按题记录状态和耗时。`.venv/Scripts/python.exe -X utf8 tests/check_eval_pipeline.py -v` 验证连续数字引用被移除、`[A]` 被保留且测试正文不出现在日志里。
