"""意图确认对外摘要；完整主体和待确认问题只用于服务器内部。"""


def normalize_dialogue_summary(value) -> dict:
    """只公开固定的四个字段，剔除额外内部状态。"""
    if value is None or value == {}:
        return {}
    if not isinstance(value, dict):
        raise ValueError("对话摘要必须为字典")
    result = {}
    for key in ("intent", "action", "requested_slot"):
        text = value.get(key, "")
        if not isinstance(text, str) or len(text) > 128 or any(ord(char) < 32 for char in text):
            raise ValueError("对话摘要文本字段无效")
        result[key] = text
    for key in ("clarification_round",):
        number = value.get(key, 0)
        if type(number) is not int or not 0 <= number <= 3:
            raise ValueError("对话摘要计数字段无效")
        result[key] = number
    return result
