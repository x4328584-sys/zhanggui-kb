"""查询图运行依赖：通过 Runtime 注入，业务状态只保存可序列化数据。"""
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Protocol


class HistoryWriter(Protocol):
    @property
    def configured(self) -> bool: ...

    async def update_user_context(self, session_id: str, query_id: str, *,
                                  text: str, rewritten_query: str,
                                  item_names: list[str]) -> None: ...


@dataclass(frozen=True)
class QueryContext:
    """同一轮共享历史存储实例；不写入 WorkflowState、日志或图输出。"""
    history_store: HistoryWriter | None = field(default=None, repr=False)
    emit: Callable[[str, dict], Awaitable[None]] | None = field(default=None, repr=False)
    defer_answer_persistence: bool = False
    allow_web_search: bool = True
