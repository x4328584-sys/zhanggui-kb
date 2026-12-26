"""轻量意图控制：问候短路、问题改写、商品对齐、单问题澄清。"""

import asyncio
from copy import deepcopy
import re

from app.query_process.dialogue.state import validate_dialogue_state, validate_entities
from app.query_process.dialogue.consistency import catalog_scope, complete_catalog_question
from app.query_process.tuning import current_query_tuning
from state import validate_task_id
from workflow_logging import log_async_step, log_step, logger
from app.query_process.comparison import PAIR
from . import followup

MAX_CLARIFICATION_ROUNDS = 3
MIN_INTENT_CONFIDENCE = 0.6


def _compact(text):
    return re.sub(r"[\s，。！？,.!?：:]+", "", text).casefold()


@log_step
def recognize_control(query, pending):
    """整句控制词与服务器候选序号优先；复合业务问题交模型理解。"""
    text = _compact(query)
    words = {
        "greet": {"你好", "您好", "嗨", "hello", "hi"},
        "help": {"帮助", "你能做什么", "你能干什么", "help"},
        "goodbye": {"再见", "拜拜", "bye"},
        "cancel": {"取消", "取消当前", "取消当前问题", "算了", "不问了"},
        "resume": {"继续", "继续刚才的问题", "接着", "继续上一个问题"},
    }
    for intent, candidates in words.items():
        if text in candidates:
            return {"intent": intent}
    if pending and pending["candidates"]:
        candidates = pending["candidates"]
        matches = [index for index, entity in enumerate(candidates) if _compact(entity["name"]) == text]
        if len(matches) == 1:
            return {"intent": "select", "index": matches[0]}
        if text in {"是", "是的", "对", "就是它", "确认", "就这个"}:
            return {"intent": "select", "index": 0 if len(candidates) == 1 else -1}
        if text in {"都不是", "不是这些", "都不对", "不是这个"}:
            return {"intent": "reject"}
        match = re.fullmatch(r"(?:选|选择)?(?:第)?([0-9]{1,2}|[一二三四五六七八九十])(?:个|项|款)?", text)
        if match:
            digit = match.group(1)
            index = int(digit) if digit.isdigit() else "一二三四五六七八九十".index(digit) + 1
            return {"intent": "select", "index": index - 1}
    return None


def _result(snapshot, task_id, intent, action, *, answer="", question="", entities=None, clarify=False):
    tuning = current_query_tuning()
    entities = deepcopy(entities or [])
    snapshot["revision"] += 1
    snapshot["last_task_id"], snapshot["last_intent"] = task_id, intent
    pending = snapshot["pending"]
    summary = {"intent": intent, "action": action,
               "requested_slot": pending["requested_slot"] if pending else "",
               "clarification_round": pending["clarification_round"] if pending else 0}
    logger.info("[intent.result] 意图=%s | 动作=%s | 已确认数=%d | 澄清轮数=%d",
                intent, action, len(entities), summary["clarification_round"])
    return {"dialogue_state": validate_dialogue_state(snapshot), "dialogue_summary": summary,
            "intent_status": "needs_clarification" if clarify else "clear", "intent_summary": intent,
            "answer": answer, "answer_citations": [], "image_urls": [],
            "clarification_question": answer if clarify else "", "clarification_round": summary["clarification_round"],
            "rewritten_query": question, "rewritten_question": question,
            "item_names": list(dict.fromkeys(entity["name"] for entity in entities)),
            "confirmed_entities": entities, "entity_candidates": deepcopy(pending["candidates"]) if pending else [],
            "answer_status": "needs_clarification" if clarify else "pending",
            "retrieval_status": "needs_clarification" if clarify else "pending",
            "retrieval_plan": {"enabled_directions": ["question_vector", "hyde_vector", "web_search"],
                "branch_top_k": tuning.branch_top_k if tuning else 5, "rrf_k": 60,
                "rrf_top_k": tuning.rrf_top_k if tuning else 10, "rerank_max_top_k": 10,
                "max_clarification_rounds": MAX_CLARIFICATION_ROUNDS, "context_max_chars": 24000}}


@log_step
def ask_for_slot(snapshot, task_id, intent, pending, *, reason="unspecified"):
    """每次请求只追问一次，最多三次；未确认产品时禁止进入检索。"""
    scope = catalog_scope(pending["question"])
    if getattr(current_query_tuning(), "dialogue32", False):
        followup.trace(task_id, reason, pending["requested_slot"], len(pending["candidates"]),
                       pending["clarification_round"] + 1)
    if pending["clarification_round"] >= MAX_CLARIFICATION_ROUNDS:
        snapshot["pending"] = None
        answer = ("暂时无法确认产品类别，已结束这次追问。请重新提供品牌和希望查询的产品类别。"
                  if scope and not scope["category"] else
                  "暂时无法确认足够的信息，已结束这次追问。请重新提供完整问题和准确的商品型号。")
        return _result(snapshot, task_id, intent, "fallback", answer=answer)
    pending["clarification_round"] += 1
    snapshot["pending"] = pending
    if pending["requested_slot"] == "question":
        if scope and not scope["category"]:
            subject = scope["subject"][:128]
            action, text = "clarify_question", f"您想了解{subject}的哪类产品型号，例如手机、显示器或其他产品类别？"
        else:
            action, text = "clarify_question", "请补充您具体想了解的问题，例如操作步骤、参数含义或遇到的故障。"
    elif pending["candidates"]:
        action = "confirm_item"
        options = "；".join(f"{index}. {entity['name']}" for index, entity in enumerate(pending["candidates"], 1))
        text = f"请确认您指的是哪个商品型号：{options}。可以回复序号或完整型号；都不是的话请重新提供型号。"
    else:
        action, text = "clarify_item", "请补充准确的商品名称或型号，我会确认知识库中的对应产品，再继续回答刚才的问题。"
    return _result(snapshot, task_id, intent, action, answer=text, question=pending["question"],
                   entities=pending["confirmed_entities"], clarify=True)


@log_step
def apply_alignment(pending, result):
    """保存明确命中和候选；未对齐任一商品就不允许扩大检索范围。"""
    if not isinstance(result, dict) or set(result) != {"confirmed_entities", "entity_candidates", "unresolved_names"}:
        raise ValueError("主体对齐结果结构无效")
    confirmed = validate_entities(result["confirmed_entities"], maximum=3)
    candidates = validate_entities(result["entity_candidates"])
    unresolved = result["unresolved_names"]
    if not isinstance(unresolved, list) or any(not isinstance(name, str) or name not in pending["item_names"] for name in unresolved):
        raise ValueError("主体未命中列表无效")
    pending["confirmed_entities"], pending["candidates"] = confirmed, candidates
    covered = {entity.get("query_name", entity["name"]) for entity in confirmed} | {entity["name"] for entity in confirmed}
    ready = not unresolved and all(name in covered for name in pending["item_names"])
    logger.info("[apply_alignment] 已确认=%d | 候选=%d | 未命中=%d | 可检索=%s", len(confirmed), len(candidates), len(unresolved), ready)
    return ready


def _retrieve(snapshot, task_id, intent, pending):
    entities = deepcopy(pending["confirmed_entities"])
    question = pending["question"]
    names = list(dict.fromkeys(entity["name"] for entity in entities))
    if names and not all(name in question for name in names):
        question = "关于" + "、".join(names) + "：" + question
    snapshot["pending"], snapshot["confirmed_entities"] = None, deepcopy(entities)
    return _result(snapshot, task_id, intent, "search_knowledge", question=question, entities=entities)


async def _reference(query, history, snapshot, task_id, *, selected=None):
    branch, question, rows = await followup.resolve(query, history, snapshot, selected=selected)
    logger.info("[dialogue32.reference] 分支=%s | 核实名称数=%d", branch, len(rows))
    old = snapshot["pending"]
    pending = dict(question=question, item_names=[], confirmed_entities=[], candidates=[],
                   requested_slot="item_names", clarification_round=old["clarification_round"] if old else 0)
    if branch == "reference_resolved":
        pending["confirmed_entities"] = rows
        result = _retrieve(snapshot, task_id, "product_query", pending)
        snap = result["dialogue_state"]
        snap["confirmed_entities"] = followup.display_order(query, snap["confirmed_entities"])
    else:
        snapshot["confirmed_entities"] = []
        if rows:
            pending.update(item_names=[followup.LABEL],
                           candidates=[dict(r, query_name=followup.LABEL) for r in rows])
        result = ask_for_slot(snapshot, task_id, "product_query", pending, reason=branch)
        if branch == "reference_question_missing":
            result["answer"] = result["clarification_question"] = "请说明要在本地手册中核对哪个型号的什么问题。"
        elif result["intent_status"] == "needs_clarification" and not rows and branch != "device_switch":
            result["answer"] = result["clarification_question"] = (
                "无法确认这个指代对应的型号。请告诉我想查询的完整型号，比较时请同时提供两款型号。")
    return {**result, "chat_history":[]}


@log_async_step
async def process_dialogue_turn(query, history, dialogue_state, task_id, *, understand=None, align=None,
                                owned=()):
    """用户问题→轻量意图确认→返回检索输入或前置回答；无嵌套Flow执行器。"""
    if not isinstance(query, str) or not query.strip() or len(query) > 4000 or not isinstance(history, list):
        raise ValueError("意图输入必须包含有效问题和历史列表")
    validate_task_id(task_id)
    snapshot = validate_dialogue_state(dialogue_state)
    if snapshot["last_task_id"] == task_id:
        raise ValueError("同一轮不能重复推进已提交的意图上下文")
    pending = snapshot["pending"]
    tuning = current_query_tuning()
    dialogue32 = getattr(tuning, "dialogue32", False)
    control = recognize_control(query, pending)
    if control:
        intent = control["intent"]
        if intent in {"select", "reject"}:
            if intent == "reject":
                pending["candidates"] = []
                pending["requested_slot"] = "item_names"
                return ask_for_slot(snapshot, task_id, "product_query", pending, reason="candidate_rejected")
            index = control["index"]
            if not 0 <= index < len(pending["candidates"]):
                return ask_for_slot(snapshot, task_id, "product_query", pending, reason="selection_invalid")
            if dialogue32 and followup.waiting(pending):
                return await _reference(query, history, snapshot, task_id, selected=index)
            chosen = deepcopy(pending["candidates"][index])
            raw_name = chosen.get("query_name") or (pending["item_names"][0] if len(pending["item_names"]) == 1 else chosen["name"])
            chosen["query_name"] = raw_name
            pending["confirmed_entities"] = [entity for entity in pending["confirmed_entities"]
                if entity.get("query_name", entity["name"]) != raw_name] + [chosen]
            pending["candidates"] = [entity for entity in pending["candidates"]
                if (entity.get("query_name") or raw_name) != raw_name]
            covered = {entity.get("query_name", entity["name"]) for entity in pending["confirmed_entities"]} | {entity["name"] for entity in pending["confirmed_entities"]}
            if pending["candidates"] or any(name not in covered for name in pending["item_names"]):
                return ask_for_slot(snapshot, task_id, "product_query", pending, reason="selection_partial")
            return _retrieve(snapshot, task_id, "product_query", pending)
        if intent in {"cancel", "goodbye"}:
            snapshot["pending"], snapshot["confirmed_entities"] = None, []
        if intent == "resume" and pending:
            return ask_for_slot(snapshot, task_id, "product_query", pending, reason="resume_pending")
        answer = {
            "greet": "您好！我可以帮您查询产品资料、操作步骤和故障处理。请告诉我具体问题和商品型号。",
            "help": "您可以提供商品型号和问题，我会检索知识库。追问时可补充型号、回复候选序号，也可说“继续”或“取消”。",
            "goodbye": "再见！本次待确认问题已结束，欢迎下次继续提问。",
            "cancel": "已取消当前问题，您可以提出新的问题。",
            "resume": "当前没有等待补充的问题，请直接告诉我您要继续了解的内容。",
        }[intent]
        return _result(snapshot, task_id, intent, "respond", answer=answer)

    if understand is None:
        from app.query_process.dialogue.understanding import understand_turn
        understand = understand_turn
    if tuning and tuning.ground_subject:
        from .subjects import rejects_prior_device
        from .scope_intent import needs_identification
        if needs_identification(query):
            snapshot["confirmed_entities"] = []
            rounds = pending["clarification_round"] if pending and pending["question"] == query.strip() else 0
            pending = dict(question=query.strip(), item_names=[], confirmed_entities=[], candidates=[],
                           requested_slot="item_names", clarification_round=rounds)
            logger.info("[intent.subject] 需要确认 | 依据=identify_device | 候选数=0")
            reply = ask_for_slot(snapshot, task_id, "product_query", pending, reason="identify_device")
            if reply["intent_status"] == "needs_clarification":
                reply["answer"] = reply["clarification_question"] = (
                    "请看手边设备的铭牌或系统里的“关于本机”，告诉我完整型号，包括末尾字母。"
                    "只需型号，不用提供序列号。")
            return {**reply, "chat_history": []}
        if rejects_prior_device(query):
            # 否定或退货时，上一轮的主体、候选与设备提示均不能替用户作选择。
            snapshot["confirmed_entities"] = []
            pending = dict(question=query.strip(),item_names=[],confirmed_entities=[],candidates=[],
                           requested_slot="item_names",clarification_round=0)
            logger.info("[intent.subject] 需要确认 | 依据=reject_previous | 候选数=0")
            return {**ask_for_slot(snapshot,task_id,"product_query",pending,reason="reject_previous"),"chat_history":[]}
    if dialogue32 and followup.applies(query, pending):
        return await _reference(query, history, snapshot, task_id)
    if getattr(tuning, "fast_subject", False):
        from app.query_process.latency import fast_subject
        verified = await fast_subject(query, snapshot, owned)
        if verified:
            rows, question = verified
            result = _retrieve(snapshot, task_id, "product_query",
                               {"confirmed_entities": rows, "question": question})
            # 与已核实的目录直达一致，省略厂商时不重复拼入型号。
            return {**result, "chat_history": [], "rewritten_query": question,
                    "rewritten_question": question}
    if align is None:
        from functools import partial
        from app.query_process.dialogue.alignment import align_item_names
        align = (partial(align_item_names, original_query=query)
                 if tuning and tuning.confirm_unique_model else align_item_names)
    from app.query_process.dialogue.understanding import validate_understanding
    understood = validate_understanding(await understand(query, deepcopy(history), deepcopy(snapshot)),
                                       original_query=query, dialogue_state=snapshot, has_history=bool(history))
    intent, operation = understood["intent"], understood["operation"]
    logger.info("[intent.understand] 意图=%s | 置信度达标=%s | 继续上文=%s | 提取商品数=%d",
                intent, understood["confidence"] >= MIN_INTENT_CONFIDENCE, operation in {"continue", "resume"}, len(understood["item_names"]))
    if intent in {"cancel", "resume", "greet", "help", "goodbye"} and understood["confidence"] >= MIN_INTENT_CONFIDENCE:
        canonical = {"cancel": "取消", "resume": "继续", "greet": "你好", "help": "帮助", "goodbye": "再见"}[intent]
        return await process_dialogue_turn(canonical, history, snapshot, task_id, understand=understand, align=align)
    if intent == "fallback" and understood["confidence"] >= MIN_INTENT_CONFIDENCE:
        return _result(snapshot, task_id, intent, "fallback", answer="目前我可以帮助查询知识库中的产品资料、操作方法和故障说明。请提供相关问题；订单办理等业务暂未接入。")
    continuing = operation in {"continue", "resume"}
    catalog_completed = bool(complete_catalog_question(query, snapshot))
    isolate_history = not continuing or catalog_completed

    def finish(output):
        if isolate_history:
            # 仅覆盖本轮工作流投影；Mongo 中的历史消息保持完整。
            output["chat_history"] = []
            logger.info("[intent.history] 分支=新主题隔离 | 本轮历史条数=0")
        return output

    if catalog_completed:
        snapshot["confirmed_entities"] = []
        pending["confirmed_entities"], pending["candidates"], pending["item_names"] = [], [], []
    if pending is None or not continuing:
        if not continuing:
            snapshot["confirmed_entities"] = []
        pending = {"question": understood["rewritten_query"].strip() or query.strip(),
                   "item_names": [], "confirmed_entities": [], "candidates": [],
                   "requested_slot": "question", "clarification_round": 0}
    elif pending["requested_slot"] == "question":
        pending["question"] = understood["rewritten_query"].strip() or query.strip()
    if understood["confidence"] < MIN_INTENT_CONFIDENCE:
        pending["requested_slot"] = "question"
        return finish(ask_for_slot(snapshot, task_id, intent, pending, reason="intent_low_confidence"))
    names = understood["item_names"]
    if (tuning and tuning.ground_subject and intent in {"product_query","knowledge_query"}
            and snapshot["pending"] is None and not catalog_completed
            and (owned or PAIR.search(query) or not (continuing and snapshot["confirmed_entities"]))):
        from .subjects import resolve
        subject_query = followup.subject_text(query) if dialogue32 else query
        decision = await asyncio.to_thread(resolve, subject_query, names, owned)
        if decision:
            reason, rows = decision
            pending.update(question=query.strip(), item_names=[], confirmed_entities=[],
                           candidates=[], requested_slot="item_names")
            if reason in {"explicit","explicit_pair","owned","owned_pair","manual","manual_pair"}:
                pending.update(item_names=[r["name"] for r in rows], confirmed_entities=rows)
                logger.info("[intent.subject] 主体复核通过 | 依据=%s",reason)
                result = finish(_retrieve(snapshot,task_id,"product_query",pending))
                if reason in {"manual","manual_pair"}:
                    # 主体过滤使用正式名称。向量检索和规划保留原句，不把目录别名重复塞进问题。
                    result.update(rewritten_query=query.strip(),rewritten_question=query.strip())
                if reason in {"owned","owned_pair"}:
                    result["verified_owned_name"] = rows[0]["name"]
                return result
            if reason=="suggest":
                label = "待确认商品"
                pending.update(item_names=[label],candidates=[dict(r,query_name=label) for r in rows])
            logger.info("[intent.subject] 需要确认 | 依据=%s | 候选数=%d",reason,len(rows))
            return finish(ask_for_slot(snapshot,task_id,"product_query",pending,reason="subject_"+reason))
    if names:
        # 多商品问题补充一个未识别型号时，保留本问题已经确认的另一侧。
        partial = pending["confirmed_entities"] if continuing and pending["requested_slot"] == "item_names" else []
        prior = partial or (snapshot["confirmed_entities"] if continuing else [])
        prior_names = {entity["name"] for entity in prior}
        covered_names = prior_names | {entity.get("query_name", entity["name"]) for entity in prior}
        unresolved_before = [name for name in pending["item_names"] if name not in covered_names]
        new_names = [name for name in names if name not in covered_names]
        if (continuing and pending["requested_slot"] == "item_names"
                and len(unresolved_before) > 1 and len(new_names) < len(unresolved_before)):
            # 多个未知对象时无法可靠判断这一个新型号替换哪一项，保留全部待解决范围。
            reply = ask_for_slot(snapshot, task_id, intent, pending, reason="several_unresolved")
            if reply["intent_status"] == "needs_clarification":
                reply["answer"] = reply["clarification_question"] = "还有多个商品尚未确认，请一次性提供这些商品的完整名称或型号，以便保留完整的查询范围。"
            return finish(reply)
        if partial:
            merged = list(dict.fromkeys([entity["name"] for entity in partial] + [name for name in names if name not in covered_names]))
            if len(merged) > 3:
                raise ValueError("补充商品后超过三项，请拆分问题")
            pending["item_names"], pending["confirmed_entities"] = merged, deepcopy(partial)
        else:
            pending["item_names"] = list(names)
            pending["confirmed_entities"] = deepcopy(prior) if set(names) == prior_names else []
        pending["candidates"] = []
    elif continuing and not pending["item_names"] and snapshot["confirmed_entities"]:
        pending["confirmed_entities"] = deepcopy(snapshot["confirmed_entities"])
        pending["item_names"] = [entity["name"] for entity in pending["confirmed_entities"]]
    if understood["needs_clarification"]:
        pending["requested_slot"] = "question"
        reason = "catalog_category_missing" if catalog_scope(pending["question"]) else "intent_question"
        return finish(ask_for_slot(snapshot, task_id, intent, pending, reason=reason))
    if intent == "product_query" and not pending["item_names"]:
        pending["requested_slot"] = "item_names"
        return finish(ask_for_slot(snapshot, task_id, intent, pending, reason="product_missing"))
    if pending["item_names"]:
        covered = {entity.get("query_name", entity["name"]) for entity in pending["confirmed_entities"]} | {entity["name"] for entity in pending["confirmed_entities"]}
        if any(name not in covered for name in pending["item_names"]):
            missing_names = [name for name in pending["item_names"] if name not in covered]
            result = await asyncio.to_thread(align, missing_names)
            if isinstance(result, dict) and isinstance(result.get("confirmed_entities"), list):
                result = {**result, "confirmed_entities": deepcopy(pending["confirmed_entities"]) + result["confirmed_entities"]}
            if not apply_alignment(pending, result):
                pending["requested_slot"] = "item_names"
                reason = "alignment_candidates" if pending["candidates"] else "alignment_unresolved"
                return finish(ask_for_slot(snapshot, task_id, intent, pending, reason=reason))
    return finish(_retrieve(snapshot, task_id, intent, pending))
