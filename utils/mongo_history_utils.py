"""节点与服务共用的历史写入入口；显式轮次键保证重试不重复入库。"""

from kb.history import HistoryUnavailable, MongoHistoryStore
from workflow_logging import logger, log_async_step


@log_async_step
async def save_chat_message(session_id, role, text, rewritten_query="", item_names=None, *,
                            query_id, store=None, image_urls=None, citations=None, status="completed",
                            dialogue_state=None, memory=None):
    """保存消息及答案附属信息；独立调用临时创建客户端，始终关闭自有客户端。"""
    owned = store is None
    target = MongoHistoryStore() if owned else store
    try:
        if not target.configured:
            raise HistoryUnavailable("历史数据库尚未配置")
        if role == "assistant":
            identifier = await target.save_answer(
                session_id, query_id, text, rewritten_query=rewritten_query,
                item_names=item_names, image_urls=image_urls, citations=citations, status=status,
                dialogue_state=dialogue_state, **({"memory": memory} if memory else {}))
        else:
            if image_urls or citations or dialogue_state is not None:
                raise ValueError("图片、引用与会话快照只支持助手消息")
            identifier = await target.save_message(session_id, role, text, query_id=query_id,
                                                    rewritten_query=rewritten_query, item_names=item_names)
        logger.info("[save_chat_message] 消息持久化完成 | 角色=%s | 图片数=%d | 引用数=%d",
                    role, len(image_urls or []), len(citations or []))
        return identifier
    finally:
        if owned:
            await target.close()


__all__ = ["save_chat_message"]
