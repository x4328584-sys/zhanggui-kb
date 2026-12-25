"""只在当前已授权会话内回顾用户消息。结果直达前端，不调用生成、检索或抽取。"""
import re

from kb.history import MongoHistoryStore
from workflow_logging import logger

_ORDINAL = re.compile(
    r"(?:请问|请告诉我|你还记得|你记得|还记得)?(?:在)?(?:本次|这次|当前|这个)?(?:对话|会话|聊天)?(?:中|里)?"
    r"(?:我)?(?P<index>第(?:[0-9]{1,5}|[零一二两三四五六七八九十]{1,3})(?:次|句|条|个|轮)|上一(?:次|条|句|轮|个)|上次|刚才|刚刚|最开始|一开始|最初)"
    r"(?:我)?(?:的)?(?:问题|消息|内容|(?:问|说|提|发|咨询)(?:过|了)?(?:的)?(?:问题|内容|话)?)"
    r"(?:是)?(?:什么|啥|哪(?:个|些)问题|什么问题|什么内容)"
    r"(?:来着|吗|呢)?[?？]?")
_SUMMARY = re.compile(r"(?:请|帮我|请帮我)?(?:总结|回顾|概括|梳理)(?:一下|下)?(?:我们|我|咱们)?(?:刚才|本次|这次|当前|这个)?(?:的)?(?:对话|会话|聊天|聊天记录|聊天内容|聊过的内容)[?？]?|(?:我们|咱们|我)(?:这次|刚才|本次)?(?:聊|问)(?:了|过)什么[?？]?")
_PRODUCTS = re.compile(r"(?:我们|我|咱们)?(?:这次|本次|刚才|之前)?(?:在)?(?:对话|会话)?(?:里|中)?(?:聊|提|问|咨询|讨论)(?:过|了|过的)(?:哪些|什么|哪几款|的)?(?:商品|产品|设备|型号)(?:有哪些|是什么)?[?？]?")


def intent(text):
    q = re.sub(r"\s+", "", text)
    if _PRODUCTS.fullmatch(q):
        return "products"
    match = _ORDINAL.fullmatch(q)
    if not match:
        return "summary" if _SUMMARY.fullmatch(q) else None
    index = match["index"]
    if index in ("最开始", "一开始", "最初"):
        return 1
    if not index.startswith("第"):
        return -1
    value = index[1:-1].replace("两","二")
    if value.isdigit():
        return int(value)
    if not re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?|[零一二三四五六七八九]", value):
        return 0
    digits = "零一二三四五六七八九"
    if "十" in value:
        tens, ones = value.split("十")
        return digits.index(tens or "一")*10 + digits.index(ones or "零")
    return digits.index(value)


def answer(store, scope, sid, task, kind):
    if not sid or not store.sessions.find_one({"_id":sid, "scope":scope}, {"_id":1}):
        return "当前会话里还没有可回顾的消息。"
    query = {"session_id":sid, "role":"user", "query_id":{"$ne":task}}
    projection = {"query_id":1,"role":1,"text":1,"content":1,"ts":1,"created_at":1,"item_names":1}
    summary = kind in ("products", "summary")
    # MongoHistoryStore 同时支持迁移前的 created_at 和新 ts，普通序号只取目标行。
    legacy = store.history.find_one({**query, "ts":{"$exists":False}}, {"_id":1})
    if legacy or summary:
        rows = sorted((MongoHistoryStore._public_record(r) for r in store.history.find(query,projection)),
                      key=lambda r:(r["ts"], r["_id"]))
        if not summary:
            rows = rows[-1:] if kind == -1 else rows[kind-1:kind] if kind else []
    else:
        direction = -1 if kind == -1 else 1
        cursor = store.history.find(query,projection).sort([("ts",direction),("_id",direction)])
        rows = [MongoHistoryStore._public_record(r) for r in cursor.skip(max(0,kind-1)).limit(1)] if kind else []
    logger.info("[memory.review] 分支=%s | 目标消息=%d", kind if summary else "ordinal", len(rows))
    if not rows:
        return "本会话中没有对应的用户消息，可能还没聊到这一轮，或历史已清空。"
    # 沿用短期历史失效过滤。不能拿后一条顶替已撤回的第一条。
    if not summary:
        safe, _ = store.model_history(scope, rows, {}, for_review=True)
        if not safe:
            return "那条消息已失效或包含不宜复述的内容，可以在原聊天中查看。"
        label = "上一条" if kind == -1 else f"第 {kind} 条"
        return f"你在本会话的{label}消息是「{safe[0]['content']}」。"
    topics, products = [], []
    for start in range(0,len(rows),100):
        batch = rows[start:start+100]
        safe = store.model_history(scope, batch, {}, for_review=True)[0]
        source = {r["query_id"]:r for r in batch}
        for msg in safe:
            text = msg["content"]
            if intent(text) is not None:
                continue
            row = source[msg["query_id"]]
            if text == row["text"]:
                products.extend(row.get("item_names", []))
            topics.append(text[:100] + ("…" if len(text)>100 else ""))
    names = list(dict.fromkeys(products))
    if kind == "products":
        return "本会话中确认过的商品有" + "、".join(names) + "。" if names else "本会话还没有可确认的商品。"
    if not topics:
        return "本会话还没有可回顾的内容。"
    unique = list(dict.fromkeys(topics))
    heading = "本会话最近 8 个话题" if len(unique)>8 else "本会话聊到的内容"
    return heading + "\n" + "\n".join(f"{i}. {t}" for i,t in enumerate(unique[-8:],1))
