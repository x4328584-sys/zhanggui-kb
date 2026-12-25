"""轻量意图上下文：已确认商品和一个待澄清问题，不恢复旧答案或检索结果。"""

from copy import deepcopy
import json
import math
import re

from workflow_logging import log_step, logger

INTENTS = {"product_query", "knowledge_query", "greet", "goodbye", "help", "cancel", "resume", "fallback", ""}


def _text(value, limit, *, empty=True):
    if (not isinstance(value, str) or len(value) > limit or (not empty and not value.strip())
            or any(ord(char) < 32 and char not in "\n\t" for char in value)):
        raise ValueError("意图上下文文本无效")
    return value


def validate_entities(value, *, maximum=9):
    """主体信息只允许服务器使用的标识、名称和检索元数据。"""
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError("意图主体列表无效")
    result = []
    allowed = {"entity_id", "name", "source", "score", "aliases", "query_name", "match_method", "score_type"}
    for row in value:
        if not isinstance(row, dict) or set(row) - allowed or not {"entity_id", "name", "source"} <= row.keys():
            raise ValueError("意图主体字段无效")
        _text(row["entity_id"], 512, empty=False)
        _text(row["name"], 128, empty=False)
        if not isinstance(row["source"], str) or row["source"] not in {"milvus", "user", "history"}:
            raise ValueError("意图主体来源无效")
        if "score" in row and (type(row["score"]) not in {int, float} or not math.isfinite(row["score"])):
            raise ValueError("意图主体分数无效")
        if "aliases" in row:
            if not isinstance(row["aliases"], list) or len(row["aliases"]) > 20:
                raise ValueError("意图主体别名无效")
            for alias in row["aliases"]:
                _text(alias, 128, empty=False)
        for key in ("query_name", "match_method", "score_type"):
            if key in row:
                _text(row[key], 128)
        result.append(deepcopy(row))
    return result


@log_step
def validate_dialogue_state(value):
    """校验、深复制持久化快照；{}初始化，损坏数据明确报错。"""
    if not isinstance(value, dict):
        raise ValueError("意图上下文必须为对象")
    if not value:
        return {"version": 1, "revision": 0, "last_task_id": "", "last_intent": "",
                "confirmed_entities": [], "pending": None}
    fields = {"version", "revision", "last_task_id", "last_intent", "confirmed_entities", "pending"}
    if set(value) != fields or type(value["version"]) is not int or value["version"] not in (1, 2):
        raise ValueError("意图上下文版本或字段无效")
    if type(value["revision"]) is not int or not 0 <= value["revision"] <= 10**12:
        raise ValueError("意图上下文修订号无效")
    _text(value["last_task_id"], 128)
    if not isinstance(value["last_intent"], str) or value["last_intent"] not in INTENTS:
        raise ValueError("意图上下文类别无效")
    validate_entities(value["confirmed_entities"], maximum=3)
    pending = value["pending"]
    if value["version"] == 2 and pending is not None:
        if not isinstance(pending, dict) or pending.get("pending_type") not in ("memory", "product"):
            raise ValueError("等待确认类型无效")
        if pending["pending_type"] == "memory":
            if set(pending) != {"pending_type", "operation", "ids", "replacement", "expires"}:
                raise ValueError("记忆确认字段无效")
            ids = pending["ids"]
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 9
                    or not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s) for s in ids)
                    or len(set(ids)) != len(ids) or type(pending["expires"]) is not int
                    or pending["operation"] not in ("forget", "correct")):
                raise ValueError("记忆候选列表无效")
            _text(pending["replacement"], 120)
            if (pending["operation"] == "correct") != bool(pending["replacement"]):
                raise ValueError("记忆更正无效")
            pending = None
        else:
            pending = {k:v for k,v in pending.items() if k != "pending_type"}
    if pending is not None:
        keys = {"question", "item_names", "confirmed_entities", "candidates", "requested_slot", "clarification_round"}
        if not isinstance(pending, dict) or set(pending) != keys:
            raise ValueError("待澄清问题字段无效")
        _text(pending["question"], 4000)
        if not isinstance(pending["item_names"], list) or len(pending["item_names"]) > 3:
            raise ValueError("待澄清商品列表无效")
        for name in pending["item_names"]:
            _text(name, 128, empty=False)
        validate_entities(pending["confirmed_entities"], maximum=3)
        validate_entities(pending["candidates"])
        if pending["requested_slot"] not in ("question", "item_names"):
            raise ValueError("待澄清字段无效")
        if type(pending["clarification_round"]) is not int or not 1 <= pending["clarification_round"] <= 3:
            raise ValueError("澄清轮数无效")
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise ValueError("意图上下文无法序列化") from None
    if size > 32768:
        raise ValueError("意图上下文超过容量上限")
    logger.info("[validate_dialogue_state] 修订=%d | 已确认商品数=%d | 等待澄清=%s",
                value["revision"], len(value["confirmed_entities"]), pending is not None)
    return deepcopy(value)
