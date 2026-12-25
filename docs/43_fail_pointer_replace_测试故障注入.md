# fail_pointer_replace：测试清单提交失败

对应 `tests/check_images.py` 的测试辅助函数，仅用于模拟目标为 new.md.images.json 时磁盘替换失败。其他 Path.replace 调用仍执行原函数。

用于确认正文已成功提交之后，即使最新清单写入失败，节点仍保留正文所引用的新对象，返回警告并跳过旧对象清理。本函数不参与业务运行。
