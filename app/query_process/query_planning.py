"""复杂问题的保守入口、结构校验与模型配置，不执行任何检索或持久化。"""

from copy import deepcopy
import os
from pathlib import Path
import re

from dotenv import load_dotenv

from app.lm.answer_utils import AnswerConfig
from app.query_process.comparison import PAIR
from app.query_process.tuning import current_query_tuning
from workflow_logging import logger, log_step

ROOT = Path(__file__).resolve().parents[2]
PLAN_KEYS = frozenset({"mode", "subqueries"})
STEP_KEYS = frozenset({"id", "query", "item_names", "depends_on", "use_hyde", "use_web"})
MAX_SUBQUERIES = 3
MAX_DEPENDENCY_DEPTH = 2
_QUESTIONS = re.compile(r"如何|怎么|怎样|哪些|多少|是否|能否|为什么|什么(?:是|协议|接口|型号|区别)")
_OBJECTIVES = re.compile(r"接口|安装|底座|故障|无信号|协议|兼容|功耗|尺寸|分辨率|刷新率|配网|重置|维护|价格|上市")


def _model_identifiers(text: str) -> set[str]:
    """只保护显式字母数字型号，不把 MQTT、RRF 等普通技术词当新商品。"""
    tokens = re.findall(r"(?<![A-Za-z0-9])[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*(?![A-Za-z0-9])", text)
    tokens += re.findall(r"(?<![A-Za-z0-9])[A-Z]{2,10}[ ]+[0-9]{2,6}[A-Za-z0-9-]*(?![A-Za-z0-9])", text)
    return {re.sub(r"[\s_.-]", "", token).casefold() for token in tokens
            if re.search(r"[A-Za-z]", token) and re.search(r"[0-9]", token)}


def _text(value, *, allow_empty=False) -> str:
    if (not isinstance(value, str) or len(value) > 4000
            or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
            or (not allow_empty and not value.strip())):
        raise ValueError("查询文本为空、类型无效或超过长度限制")
    return value.strip()


@log_step
def get_query_plan_context(state: dict) -> dict:
    """读取已确认的问题与商品边界；返回独立副本，不从历史推测新商品。"""
    if not isinstance(state, dict):
        raise ValueError("查询规划状态必须为字典")
    query = next((state[key] for key in ("rewritten_query", "rewritten_question", "original_query", "original_question")
                  if isinstance(state.get(key), str) and state[key].strip()), "")
    query = _text(query)
    original = state.get("original_query", state.get("original_question", query))
    original = _text(original, allow_empty=True) or query
    names = state.get("item_names", [])
    if (not isinstance(names, list) or len(names) > 3
            or any(not isinstance(name, str) or not name.strip() or len(name) > 128
                   or name != name.strip() or any(0xD800 <= ord(c) <= 0xDFFF for c in name) for name in names)):
        raise ValueError("已确认商品范围无效")
    plan = state.get("retrieval_plan", {})
    if not isinstance(plan, dict):
        raise ValueError("检索方向配置必须为字典")
    directions = plan.get("enabled_directions", ["question_vector", "hyde_vector", "web_search", "knowledge_graph"])
    if not isinstance(directions, list) or any(not isinstance(direction, str) for direction in directions):
        raise ValueError("检索方向配置无效")
    return {"query": query, "original_query": original, "item_names": list(dict.fromkeys(names)),
            "use_hyde": "hyde_vector" in directions, "use_web": "web_search" in directions}


def shared_series(state):
    from app.query_process.dialogue.catalog_mentions import series_parts
    scope=state.get("item_names") or []
    if (not getattr(current_query_tuning(),"catalog_mentions",False)
            or len(scope)!=1 or state.get("memory_comparison")):
        return []
    return series_parts(state.get("original_query") or "",scope[0])


@log_step
def needs_query_plan(state: dict) -> bool:
    """仅复杂目标启用规划；逗号、长问题、单个品牌或历史消息本身不会触发。"""
    if ((os.getenv("QUERY_PLAN_ENABLED") or "true").strip().lower() in {"0", "false", "no", "off"}
            or not isinstance(state, dict) or state.get("query_execution_mode") == "stub"
            or state.get("intent_status") in {"pending", "needs_clarification"} or state.get("answer")):
        logger.info("[needs_query_plan] 跳过规划 | 原因=禁用或前置状态")
        return False
    if state.get("memory_comparison") and state.get("item_names"):
        return True
    if shared_series(state):
        return True
    reason = "simple"
    if is_scoped_comparison(state):
        logger.info("[needs_query_plan] 分支=双商品对比 | 启用=True")
        return True
    for key in ("rewritten_query", "rewritten_question", "original_query", "original_question"):
        query = state.get(key)
        if not isinstance(query, str) or not query.strip():
            continue
        if re.search(r"先.{2,100}(?:再|然后|之后)", query) or re.search(
                r"(?:根据|依据|基于).{2,100}(?:查到|查出|查得|结果|协议|参数).{0,60}(?:判断|检查|匹配|查找|查询)", query):
            reason = "dependency"
            break
        # 至少两段各自包含问法，避免“如何判断是否兼容”被拆成两个问题。
        clauses = re.split(r"[，,；;。？?\n]|(?:以及|并且|另外|同时|还要)", query)
        if sum(bool(_QUESTIONS.search(clause)) for clause in clauses if clause.strip()) >= 2:
            reason = "multiple_questions"
            break
        objectives = set(_OBJECTIVES.findall(query))
        if len(objectives) >= 2 and re.search(r"[、；;]|(?:以及|并且|同时|分别|和)", query):
            reason = "multiple_objectives"
            break
        if re.search(r"比较|对比|各自|分别", query) and len(state.get("item_names") or []) >= 2:
            reason = "multiple_products"
            break
    logger.info("[needs_query_plan] 分支=%s | 启用=%s", reason, reason != "simple")
    return reason != "simple"


@log_step
def single_query_plan(state: dict) -> dict:
    """失败回退保留父问题、商品范围和原有可用检索方向。"""
    context = get_query_plan_context(state)
    return {"mode": "single", "subqueries": [{"id": "q1", "query": context["query"],
            "item_names": context["item_names"], "depends_on": [],
            "use_hyde": context["use_hyde"], "use_web": context["use_web"]}]}


def is_scoped_comparison(state):
    """P26 只处理已确认的两款商品。未指定目标的换购保留全库选购分支。"""
    tuning = current_query_tuning()
    if not (tuning and tuning.ground_subject) or state.get("memory_comparison"):
        return False
    names = state.get("item_names") or []
    if len(names)!=2 or names[0]==names[1] or not all(isinstance(n,str) and n.strip() for n in names):
        return False
    verified = state.get("confirmed_entities")
    if verified is not None and (not isinstance(verified,list) or len(verified)!=2 or
            not all(isinstance(e,dict) and e.get("name") in names for e in verified)
            or {e["name"] for e in verified}!=set(names)):
        return False
    return any(isinstance(state.get(k),str) and PAIR.search(state[k])
               for k in ("original_query","original_question","rewritten_query","rewritten_question"))


def split_covers_pair(plan, names):
    """检查计划没有混查、漏掉一侧或把对方型号塞进本侧查询。"""
    if plan["mode"]=="single":
        return False
    covered = set()
    for step in plan["subqueries"]:
        if len(step["item_names"])!=1:
            return False
        name = step["item_names"][0]
        if name not in names:
            return False
        other = names[1] if name==names[0] else names[0]
        foreign = _model_identifiers(other)-_model_identifiers(name)
        if foreign.intersection(_model_identifiers(step["query"])) or (
                other not in name and other.casefold() in step["query"].casefold()):
            return False
        covered.add(name)
    return covered==set(names)


def is_open_replacement(state, *, allow_legacy=False):
    """校验换购意图和旧机。旧配置可校验已有计划，但不触发新配置的自动回退。"""
    names = state.get("item_names") or []
    if state.get("memory_comparison") is not True or len(names) != 1:
        return False
    old = names[0]
    entities = state.get("confirmed_entities")
    if entities is not None and (not isinstance(entities, list) or len(entities) != 1
                                 or not isinstance(entities[0], dict) or entities[0].get("name") != old):
        return False
    question = state.get("original_query") or state.get("original_question") or ""
    facts = state.get("memory_context") or []
    confirmed = [m for m in facts if m.get("confirmed_item")]
    if any(m.get("category") != "owned_item" or m["confirmed_item"] != old for m in confirmed):
        return False
    from app.query_process.dialogue.subjects import open_comparison
    tuning = current_query_tuning()
    if tuning and tuning.ground_subject:
        return bool(confirmed and open_comparison(question))
    return bool(allow_legacy and open_comparison(question, legacy_old=old))


def replacement_fallback(state):
    """换购未指定新机，保留一条无型号的选购检索和一条原机检索。"""
    if not is_open_replacement(state):
        raise ValueError("非开放换购场景")
    ctx = get_query_plan_context(state)
    old = ctx["item_names"][0]
    # 仅使用用户本轮出现的品类与功能，不复制记忆、品牌、数字或型号。
    from app.query_process.dialogue.consistency import PRODUCT_CATEGORIES
    q = ctx["original_query"]
    kind = next((k for k in PRODUCT_CATEGORIES if k in q),"设备")
    terms = re.findall(r"开机|电源|噪声|静音|制冷|节能|能效|耗电|适用面积|重量|续航|容量|屏幕|内存",q)
    topic = " ".join(dict.fromkeys([*_OBJECTIVES.findall(q),*terms])) or "规格与功能"
    steps = [dict(id="q1",query=f"推荐适合的{kind} {topic}",item_names=[]),
             dict(id="q2",query=f"{old} {topic}",item_names=[old])]
    return validate_query_plan(dict(mode="parallel",subqueries=[
        dict(step,depends_on=[],use_web=False,use_hyde=False) for step in steps]),state)


def pair_fallback(state):
    """用当前用户给出的技术诉求构造两个独立的本地检索问题。"""
    ctx = get_query_plan_context(state)
    names = ctx["item_names"]
    if not is_scoped_comparison(state):
        raise ValueError("双商品回退缺少已确认的比较对象")
    text = ctx["original_query"] if PAIR.search(ctx["original_query"]) else ctx["query"]
    if getattr(current_query_tuning(), "dialogue32", False):
        from app.query_process.dialogue.followup import ordered_pair
        if ordered_pair(ctx["original_query"], ctx["query"], names):
            # 改写已将推荐序号替换为确认型号。下方去除型号后只留下真实比较条件。
            text = ctx["query"]
            logger.info("[pair_fallback] 已按确认型号消解两个推荐序号")
    for m in state.get("memory_context",[]):
        if m.get("text"):
            text = text.replace(m["text"]," ")
    text = re.sub(r"\[M\d+\]", " ", text)
    for name in sorted(names,key=len,reverse=True):
        text = re.sub(r"\s*".join(map(re.escape,name.split())), " ", text, flags=re.I)
    ids = set().union(*(_model_identifiers(n) for n in names))
    def drop_id(match):
        token = match.group()
        return " " if _model_identifiers(token)&ids else token
    text = re.sub(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", drop_id, text)
    text = re.sub(r"(?:我家里|我家|我的|我)?(?:之前|上次|以前|原来|现在|目前)?"
                  r"(?:在用|用的|买过|购买|买)?的?那(?:台|款|部|个)|"
                  r"(?:我家里|我家|我)(?:之前|以前|原来|在用|现在用)的|我想换成"," ",text)
    text = re.sub(r"哪(?:一)?(?:款|台|个)更[轻重]|谁更[轻重]","重量",text)
    text = re.sub(r"对比|比较|相比|分别|各自|有什么区别|一不一样|一样吗|有什么不同"," ",text)
    topic = re.sub(r"\s+"," ",text).strip(" ：:，,。、和跟与的比？?")[:1200] or "规格与功能"
    def make_plan(subject):
        steps = [dict(id=f"q{i}", query=f"{name} {subject}".strip(), item_names=[name],
                      depends_on=[],use_web=False,use_hyde=False) for i,name in enumerate(names,1)]
        return validate_query_plan(dict(mode="parallel",subqueries=steps),state)
    try:
        plan = make_plan(topic)
        if split_covers_pair(plan,names):
            return plan
    except ValueError:
        # 拼接、截断可能产生额外型号。第二次只使用经确认的商品名及通用主题。
        pass
    return make_plan("规格与功能")


@log_step
def validate_query_plan(value, state: dict) -> dict:
    """严格校验模型计划；限制数量、依赖深度、商品范围和已关闭的检索方向。"""
    context = get_query_plan_context(state)
    if not isinstance(value, dict) or set(value) != PLAN_KEYS:
        raise ValueError("查询计划必须只包含 mode 与 subqueries")
    mode, steps = value["mode"], value["subqueries"]
    if not isinstance(mode, str) or mode not in {"single", "parallel", "sequential"}:
        raise ValueError("查询计划模式无效")
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_SUBQUERIES:
        raise ValueError("子查询数量必须为一至三项")
    if (mode == "single") != (len(steps) == 1):
        raise ValueError("单题模式与子查询数量不一致")
    known_identifiers = _model_identifiers("\n".join(
        [context["query"], context["original_query"], *context["item_names"]]))
    depths, found_edge, seen_queries = {}, False, set()
    allow_catalog = mode != "single" and is_open_replacement(state, allow_legacy=True)
    has_scoped_step = False
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict) or set(step) != STEP_KEYS:
            raise ValueError("子查询字段不符合约定")
        if step["id"] != f"q{index}":
            raise ValueError("子查询编号必须按顺序为 q1 至 q3")
        query = _text(step["query"])
        if mode != "single" and state.get("memory_context"):
            allowed = context["original_query"]+" "+context["query"]+" "+" ".join(context["item_names"])
            for fact in state["memory_context"]:
                text = fact["text"].strip()
                values = re.findall(r"\d+(?:\.\d+)?\s*(?:平方米|平米|㎡|元|块|平)",text)
                if (re.search(r"\[M\d+\]",query) or
                        any(v and v in query and v not in allowed for v in (text,*values))):
                    raise ValueError("子查询不能携带客户原始记忆")
        if query != step["query"] or query in seen_queries:
            raise ValueError("子问题不得重复或含首尾空白")
        if mode != "single" and len(query) > 1600:
            raise ValueError("多题计划的每个子问题最多1600字符，须预留依赖证据长度")
        if _model_identifiers(query) - known_identifiers:
            raise ValueError("子问题不得添加原问题或确认范围之外的明确型号")
        seen_queries.add(query)
        names = step["item_names"]
        if (not isinstance(names, list) or len(names) > 3
                or any(not isinstance(name, str) for name in names)
                or len(set(names)) != len(names) or not set(names).issubset(context["item_names"])
                or (bool(context["item_names"]) != bool(names) and not (
                    allow_catalog and not names and re.search(r"推荐|适合|选购|选型|候选|匹配", query)
                    and not _model_identifiers(query) and not any(n in query for n in context["item_names"])))):
            raise ValueError("子查询不得扩大或丢弃父商品范围")
        has_scoped_step |= bool(names)
        dependencies = step["depends_on"]
        if (not isinstance(dependencies, list) or any(not isinstance(dep, str) for dep in dependencies)
                or len(dependencies) != len(set(dependencies)) or any(dep not in depths for dep in dependencies)):
            raise ValueError("依赖只能指向已声明的前序子查询")
        depth = 1 + max((depths[dep] for dep in dependencies), default=0)
        if depth > MAX_DEPENDENCY_DEPTH:
            raise ValueError("子查询依赖深度不得超过两层")
        depths[step["id"]] = depth
        found_edge = found_edge or bool(dependencies)
        for flag in ("use_hyde", "use_web"):
            if type(step[flag]) is not bool or (step[flag] and not context[flag]):
                raise ValueError("子查询不得启用已关闭方向，方向标记必须为布尔值")
        if mode == "single" and (query != context["query"] or names != context["item_names"]):
            raise ValueError("单题计划必须完整保留父问题与商品范围")
    if mode != "single" and state.get("memory_comparison") is True and not has_scoped_step:
        raise ValueError("换购比较必须保留原商品检索")
    if (mode == "sequential") != found_edge:
        raise ValueError("依赖关系与计划模式不一致")
    result = deepcopy(value)
    prerequisites = {dep for step in steps for dep in step["depends_on"]}
    restored = 0
    for step in result["subqueries"]:
        if step["id"] in prerequisites and context["use_hyde"] and not step["use_hyde"]:
            step["use_hyde"] = True
            restored += 1
    if restored:
        logger.info("[validate_query_plan] 前置子题保留已启用HyDE | 子题数=%d", restored)
    logger.info("[validate_query_plan] 模式=%s | 子查询数=%d | 深度=%d | 输出=query_plan",
                mode, len(steps), max(depths.values()))
    return result


@log_step
def load_query_plan_config() -> AnswerConfig:
    """规划复用文本模型；总时限默认25秒，最多两次仅传输重试，无结构重试。"""
    load_dotenv(ROOT / ".env", override=False)
    env = lambda name: (os.getenv(name) or "").strip()
    try:
        timeout = float(env("QUERY_PLAN_TIMEOUT") or "25")
        attempts = int(env("QUERY_PLAN_MAX_ATTEMPTS") or "2")
        if not 1 <= timeout <= 30 or not 1 <= attempts <= 2:
            raise ValueError("查询规划时限或重试配置超限")
        return AnswerConfig(
            model=env("QUERY_PLAN_LLM_MODEL") or env("LLM_DEFAULT_MODEL") or "qwen-flash",
            base_url=env("QUERY_PLAN_LLM_BASE_URL") or env("OPENAI_API_BASE"),
            api_key=env("QUERY_PLAN_LLM_API_KEY") or env("OPENAI_API_KEY"),
            temperature=0.0, timeout=timeout, max_attempts=attempts,
            max_tokens=int(env("QUERY_PLAN_MAX_TOKENS") or "1800"), max_chars=10000,
        )
    except (TypeError, ValueError):
        raise ValueError("查询规划模型配置缺失或无效，请检查 QUERY_PLAN_* 和共享文本模型配置") from None


__all__ = ["needs_query_plan", "validate_query_plan", "single_query_plan", "load_query_plan_config",
           "get_query_plan_context", "MAX_SUBQUERIES", "MAX_DEPENDENCY_DEPTH"]
