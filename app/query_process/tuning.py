"""同题对照评测用的查询参数。ContextVar 随当前 LangGraph 调用传播。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
import math
import os


@dataclass(frozen=True)
class QueryTuning:
    branch_top_k: int = 10
    rrf_top_k: int = 20
    rerank_min: int = 4
    score_drop: float = 0.20
    focused_answer: bool = False
    local_primary_score: float = 0.70
    # None 沿用旧配置。整数共享容量，二元组分别指定 Dense 和 Sparse 初筛数。
    ann_candidate_k: int | tuple[int, int] | None = None
    ranker_weights: tuple[float, float] = (0.8, 0.2)
    # 第二阶段仅对本地证据使用，网页分支沿用原有筛选规则。
    min_relevance: float = 0.10
    local_cap: int = 10
    match_model: bool = False
    check_units: bool = False
    branch_fusion: str = "weighted"
    strict_support: bool = False
    confirm_unique_model: bool = False
    ground_subject: bool = False
    manual_names: bool = False
    manual_context: bool = False
    table_views: bool = False
    manual_rerank: bool = False
    grounded_answer: bool = False
    gap_only: bool = False
    table_kv: bool = False
    adjacent_steps: bool = False
    heading_view: str = "raw"
    catalog_mentions: bool = False
    refine_scope: bool = False
    answer32: bool = False
    retrieval32: bool = False
    dialogue32: bool = False
    partial_gap: bool = False
    protect_score: float | None = None
    fast_subject: bool = False
    manual_first: bool = False
    adaptive_hyde: bool = False

    @property
    def candidate_limits(self) -> tuple[int, int]:
        value = self.branch_top_k if self.ann_candidate_k is None else self.ann_candidate_k
        return value if isinstance(value, tuple) else (value, value)

    def __post_init__(self):
        speed = (self.fast_subject, self.manual_first, self.adaptive_hyde)
        if any(type(v) is not bool for v in speed) or (
                any(speed) and not (self.answer32 and self.retrieval32 and self.dialogue32)):
            raise ValueError("P33 加速策略须基于完整 P32")
        if (self.branch_fusion not in ("weighted","rank","protect1","protect2")
                or type(self.strict_support) is not bool or type(self.ground_subject) is not bool
                or type(self.manual_names) is not bool or type(self.manual_context) is not bool
                or type(self.table_views) is not bool or type(self.manual_rerank) is not bool
                or type(self.grounded_answer) is not bool
                or any(type(v) is not bool for v in (self.gap_only, self.table_kv, self.adjacent_steps,
                                                    self.catalog_mentions, self.refine_scope, self.partial_gap,
                                                    self.answer32, self.retrieval32, self.dialogue32))
                or (any((self.answer32, self.retrieval32, self.dialogue32)) and not self.refine_scope)
                or (self.refine_scope and not (self.catalog_mentions and self.ground_subject))
                or (self.partial_gap and not self.gap_only)
                or (self.protect_score is not None and (type(self.protect_score) not in (int,float)
                    or not self.min_relevance <= self.protect_score <= 1))
                or self.heading_view not in ("raw", "leaf", "path2")):
            raise ValueError("融合或回答策略错误")
        if (type(self.local_cap) is not int or type(self.rerank_min) is not int
                or not 1 <= self.rerank_min <= self.local_cap <= 10
                or type(self.min_relevance) not in (int, float) or not 0 <= self.min_relevance <= 1
                or type(self.score_drop) not in (int, float) or not 0 < self.score_drop <= 1
                or type(self.match_model) is not bool or type(self.check_units) is not bool):
            raise ValueError("重排参数无效")
        if (type(self.branch_top_k) is not int or self.branch_top_k < 1
                or type(self.rrf_top_k) is not int or not 1 <= self.rrf_top_k <= 1000
                or len(self.candidate_limits) != 2
                or any(type(n) is not int or not self.branch_top_k <= n <= 16384
                       for n in self.candidate_limits)):
            raise ValueError("每路初筛数须为正整数且不小于融合返回数")
        w = self.ranker_weights
        if (not isinstance(w, tuple) or len(w) != 2
                or any(type(x) not in (int, float) or not 0 <= x <= 1 for x in w)
                or not math.isclose(sum(w), 1)):
            raise ValueError("混合检索权重应为和为 1 的两个非负数")


def recall_only(pool: int | tuple[int, int], branch: int, rrf: int = 10,
                weights=(0.8, 0.2)) -> QueryTuning:
    """只改变召回预算和两路权重，保留线上重排、回答与本地证据设置。"""
    return QueryTuning(ann_candidate_k=pool, branch_top_k=branch, rrf_top_k=rrf,
                       ranker_weights=weights, rerank_min=1, score_drop=0.10)


RECALL_PROFILES = {
    "p1-dense20": recall_only((20, 5), 5),
    "p1-sparse20": recall_only((5, 20), 5),
    "p1-10x5": recall_only(10, 5),
    "p1-20x5": recall_only(20, 5),
    "p1-10x8": recall_only(10, 8),
    "p1-10x10": recall_only(10, 10),
    "p1-20x8": recall_only(20, 8),
    "p1-20x10": recall_only(20, 10),
    "p1-20x10-w65": recall_only(20, 10, weights=(0.65, 0.35)),
    "p1-20x15-cut10": recall_only(20, 15, 10),
    "p1-20x15": recall_only(20, 15, 15),
    "p1-25x5": recall_only(25, 5),
    "p1-25x7": recall_only(25, 7),
    "p1-25x8": recall_only(25, 8),
    "p1-25x8-w65": recall_only(25, 8, 10, (0.65, 0.35)),
    "p1-25x10": recall_only(25, 10),
    "p1-25x15": recall_only(25, 15, 15),
    "p1-25x15-w65": recall_only(25, 15, 15, (0.65, 0.35)),
    "p1-30x20": recall_only(30, 20, 20),
    "p1-30x20-w65": recall_only(30, 20, 20, (0.65, 0.35)),
}


def rerank_only(*, floor=.10, gap=.10, minimum=1, cap=10, model=False, units=False) -> QueryTuning:
    """固定第一阶段候选池，独立控制本地筛选。"""
    return replace(RECALL_PROFILES["p1-25x8"], rerank_min=minimum, score_drop=gap,
                   min_relevance=floor, local_cap=cap, match_model=model, check_units=units)


RERANK_PROFILES = {
    "p2-model": rerank_only(model=True),
    "p2-units": rerank_only(units=True),
    "p2-guard": rerank_only(model=True, units=True),
    "p2-guard5": rerank_only(model=True, units=True, cap=5),
}


P25_BASE = replace(RERANK_PROFILES["p2-guard5"], check_units=False)
P25_PROFILES = {
    "p25-units": RERANK_PROFILES["p2-guard5"],
    "p25-no-units": P25_BASE,
    "p25-support": replace(P25_BASE, strict_support=True),
    "p25-50x8": replace(P25_BASE, ann_candidate_k=(50,25), strict_support=True),
    "p25-50x10": replace(P25_BASE, ann_candidate_k=(50,25), branch_top_k=10, strict_support=True),
    "p25-subject": replace(P25_BASE, ann_candidate_k=(50,25), strict_support=True, confirm_unique_model=True),
    "p25-protect1": replace(P25_BASE, branch_fusion="protect1"),
    "p25-protect2": replace(P25_BASE, branch_fusion="protect2"),
    "p25-rank": replace(P25_BASE, branch_fusion="rank"),
}

P26 = replace(P25_PROFILES["p25-subject"], ground_subject=True, manual_names=True)
P27 = replace(P26, manual_context=True, table_views=True)
P28_ANSWER = replace(P27, grounded_answer=True)
P31 = replace(P26, catalog_mentions=True, refine_scope=True)
P32 = replace(P31, answer32=True, retrieval32=True, dialogue32=True)

# 离线对照组保持独立，普通服务的附加开关在 current_query_tuning 中单独处理。
PROFILES = {
    "baseline": None,
    "recall": QueryTuning(),
    "answer": QueryTuning(focused_answer=True),
    "local-evidence": QueryTuning(focused_answer=True, local_primary_score=0.55),
    **RECALL_PROFILES,
    **RERANK_PROFILES,
    **P25_PROFILES,
    "p26-original": replace(P25_PROFILES["p25-subject"], ground_subject=True),
    "p26-subject": P26,
    "p27-manual": P27,
    "p28-retrieval": replace(P27, manual_rerank=True),
    "p28-answer": P28_ANSWER,
    "p28-combined": replace(P27, manual_rerank=True, grounded_answer=True),
    # P29 单变量对照。回答组固定 P28 阅读视图，重排组固定 P27 的查询和筛选。
    "p29-gap": replace(P28_ANSWER, gap_only=True),
    "p29-table": replace(P28_ANSWER, table_kv=True),
    "p29-steps": replace(P28_ANSWER, adjacent_steps=True),
    "p29-answer": replace(P28_ANSWER, gap_only=True, table_kv=True, adjacent_steps=True),
    "p29-raw": P27,
    "p29-leaf": replace(P27, heading_view="leaf"),
    "p29-path2": replace(P27, heading_view="path2"),
    "p30-scope": replace(P26, catalog_mentions=True),
    "p31-scope": P31,
    "p32-answer": replace(P31, answer32=True),
    "p32-retrieval": replace(P31, retrieval32=True),
    "p32-dialogue": replace(P31, dialogue32=True),
    "p32-combined": P32,
    "p33-subject": replace(P32, fast_subject=True),
    "p33-local": replace(P32, manual_first=True),
    "p33-hyde": replace(P32, adaptive_hyde=True),
    "p33-combined": replace(P32, fast_subject=True, manual_first=True, adaptive_hyde=True),
    "p30-score50": replace(P27, protect_score=.50),
    "p30-score60": replace(P27, protect_score=.60),
    "p30-gap": replace(P28_ANSWER, gap_only=True, partial_gap=True),
}
_override: ContextVar[str | None] = ContextVar("query_profile", default=None)


def current_query_tuning() -> QueryTuning | None:
    override = _override.get()
    name = override or os.getenv("RAG_QUERY_PROFILE") or "baseline"
    # 仅普通启动继承手册优先。显式试用页和离线对照必须保持各自的原始语义。
    if override is None and name == "p32-combined" and os.getenv("ZG_P32_MANUAL_FIRST") == "1":
        return PROFILES["p33-local"]
    if name not in PROFILES:
        raise ValueError("未知检索参数组")
    return PROFILES[name]


@contextmanager
def use_query_profile(name: str):
    if name not in PROFILES:
        raise ValueError("未知检索参数组")
    token = _override.set(name)
    try:
        yield
    finally:
        _override.reset(token)
