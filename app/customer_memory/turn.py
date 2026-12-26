"""在商品确认前处理记忆操作，已有商品确认继续由原引擎校验。"""
import asyncio
import re
import time

from app.query_process.dialogue.engine import recognize_control
from app.query_process.dialogue import followup
from app.query_process.dialogue.scope_intent import needs_identification
from app.query_process.dialogue.state import validate_dialogue_state
from app.query_process.tuning import current_query_tuning
from app.query_process.dialogue.subjects import open_comparison, refers_to_device, supporting_fact
from workflow_logging import log_async_step, logger
from . import lookup, review
from app.recommendation import catalog, printers, requirements
from .facts import BUDGET, budget_scope, budget_update, candidates, record_slot, sanitize, slot, valid
from .store import Conflict


def upgrade(value):
    snapshot = validate_dialogue_state(value)
    if snapshot["version"] == 1:
        snapshot["version"] = 2
        if snapshot["pending"]:
            snapshot["pending"]["pending_type"] = "product"
    return snapshot


def direct(snap, task, text, pending=None, *, extract=False):
    snap.update(pending=pending, revision=snap["revision"]+1, last_task_id=task,
                confirmed_entities=[], last_intent="")
    return {"dialogue_state": validate_dialogue_state(snap), "answer": text,
            "intent_status": "needs_clarification" if pending else "clear",
            "answer_status": "needs_clarification" if pending else "pending",
            "item_names": [], "confirmed_entities": [], "memory_extract": extract,
            "memory_control": not extract, "chat_history": [], "memory_context": []}


def apply_action(store, scope, pending, index, task):
    doc = pending["ids"][index]
    try:
        if pending["operation"] == "forget":
            store.retire(scope, doc)
            return "已停用这条记忆，后台将同步删除。"
        store.edit(scope, doc, pending["replacement"], task)
        return "已更正这条记忆。"
    except Conflict:
        return "这条记忆已变更，请重新查看。"
    except ValueError:
        return "新内容不符合该类记忆的要求，原记录已保留。"


def mutation(text, rows):
    if re.search(r"你忘了吗|怎么忘|如何删除|不要删除|别忘|不要忘|没让你",text):
        return None
    match = re.fullmatch(r"(?:请|帮我|请帮我)?(?:忘记|忘掉|删除|删掉|移除|清除)(.+)|把(.+?)(?:删掉|删了|删除|忘掉|忘记)", text)
    replacement = ""
    if match:
        key = match[1] or match[2]
        key = re.sub("^(?:关于|我的|我家|我)|(?:那条|这条|的记忆|记忆|那条记忆|记录|的信息|的)$", "", key)
        hits = [r for r in rows if key and key in r["fact_text"]]
        if not hits and key in ("", "那条", "这条"):
            hits = rows if len(rows)>1 else []
    else:
        change = re.fullmatch(r"(?:请)?(?:把|将)?(.+?)(?:现在)?(?:改成|改为|更正为|更正成)(.+)", text)
        room = slot("usage_env", text)
        budget = budget_update(text)
        if budget:
            replacement, amount, explicit = budget
            scope = budget_scope(replacement)
            available = [r for r in rows if r["category"]=="buying_pref" and BUDGET.search(r["fact_text"])]
            if amount:
                available = [r for r in available if re.search(
                    r"(?<!\d)" + re.escape(amount) + r"(?!\d)",r["fact_text"])]
            hits = [r for r in available if record_slot(r)==scope]
            if explicit and scope=="budget:通用" and not hits:
                hits = available
            if not hits and amount:
                return {"operation":"correct"}, []
            if len(hits)==1 and hits[0]["fact_text"] == replacement:
                return None
        elif room and valid(text, "usage_env"):
            hits = [r for r in rows if record_slot(r) == room and r["fact_text"] != text]
            replacement = text
        elif change and not BUDGET.search(text) and not re.search(r"[？?]|怎么|如何|是否|吗$", text):
            key = re.sub("^(?:我家|我的|我)", "", change[1]).strip()
            hits = [r for r in rows if key and key in r["fact_text"]]
            replacement = change[2]
            if hits and not valid(replacement, hits[0]["category"]):
                replacement = key + change[2]
        else:
            return None
        if not hits:
            return None
    return {"pending_type":"memory", "operation":"correct" if replacement else "forget",
            "ids":[r["_id"] for r in hits[:9]], "replacement":replacement,
            "expires":int(time.time())+600}, hits[:9]


@log_async_step
async def handle(state, memory, dialogue):
    scope, task = state["memory_scope"], state["task_id"]
    raw = state.get("original_query") or state["original_question"]
    if getattr(current_query_tuning(), "retrieval32", False):
        from .manual_settings import SENSITIVE, firmware_turn
        if SENSITIVE.search(raw):
            return await firmware_turn(raw, upgrade(state.get("dialogue_state", {})), task, dialogue)
    text = sanitize(raw).strip("。!！ ")
    dialogue32 = getattr(current_query_tuning(), "dialogue32", False)
    snap = upgrade(state.get("dialogue_state", {}))
    pending, history = snap["pending"], state.get("chat_history", [])
    store = memory.store
    logger.info("[memory.turn] 待确认类型=%s", pending["pending_type"] if pending else "无")
    # 单独询价不能把客户预算当商品价格，也不能把“售价多少”误报为地址信息。
    if "预算" not in raw and re.fullmatch(r"[^，,。；;？?\n]{0,90}(?:售价|建议零售价|零售价|报价|价格|卖价|多少钱|卖多少|什么价)"
                    r"(?:是|为|大概)?(?:多少|多少元|多少钱|什么)?(?:吗|呢)?[？?。]?",raw.strip()):
        return direct(snap,task,"当前没有可核实的商品报价，无法确认售价或判断是否在预算内。请以销售渠道的实际报价为准。")
    if not text:
        return direct(snap, task, "请去掉地址、联系方式或订单信息后再描述商品问题。")
    if pending and re.fullmatch(r"取消(?:当前问题)?|算了|不问了|不用了", text):
        return direct(snap, task, "已取消，没有修改记忆。")
    if pending and pending["pending_type"] == "memory":
        select = re.fullmatch(r"(?:选择?|第)?\s*([0-9]{1,2}|[一二三四五六七八九])\s*(?:条|项|个)?", text)
        snap["pending"] = None
        if select:
            if pending["expires"] <= time.time():
                return direct(snap, task, "确认已过期，请重新指定。")
            n = int(select[1]) if select[1].isdigit() else "一二三四五六七八九".index(select[1])+1
            if not 1 <= n <= len(pending["ids"]):
                if dialogue32:
                    followup.trace(task, "memory_invalid_selection", "memory", len(pending["ids"]))
                return direct(snap, task, "请回复列表中的序号，或回复取消。", pending)
            reply = await asyncio.to_thread(apply_action, store, scope, pending, n-1, task)
            memory.worker.wake.set()
            return direct(snap, task, reply)
        pending = None
    # 只把原引擎认识的 V1 商品状态交给它，提交时再升级。
    product = bool(pending and recognize_control(text, pending))
    kind = review.intent(text) if not product else None
    if kind is not None:
        reply = await asyncio.to_thread(review.answer, store, scope, state.get("session_id"), task, kind)
        return direct(snap, task, reply)
    if pending:
        pending.pop("pending_type", None)
    snap["version"] = 1
    question = pending["question"] if product else text
    if dialogue32 and ((product and followup.waiting(pending)) or followup.applies(text, pending)):
        # 已有明确序号范围或短指代。不从客户账本补入旧机，也不向外发送个人使用场景。
        result = await dialogue(text, history, snap, task)
        if product and not result.get("answer"):
            question = result.get("rewritten_query") or question
        return {**result, "dialogue_state":upgrade(result["dialogue_state"]),
                "memory_context":[], "memory_extract":False, "memory_control":product,
                "original_question":question, "original_query":question}
    extract = not product and bool(candidates(text))
    selection = ""
    if not product:
        first, _, rest = text.partition("，")
        if first.startswith(("忘记","忘掉","删除","删掉","更正","清除","移除")):
            pending = snap["pending"] = None
            snap["confirmed_entities"] = []
        if (re.search("忘|删除|删掉|删了|清除|移除|改成|改为|更正", first)
                or slot("usage_env", first) or budget_update(first)):
            rows = await asyncio.to_thread(store.mutation_candidates, scope)
            action = mutation(first, rows)
            logger.info("[memory.turn] 管理指令匹配 | 有效记录=%d | 可选项=%d",
                        len(rows), len(action[1]) if action else 0)
            if action:
                ticket, hits = action
                snap["version"] = 2
                if not hits:
                    return direct(snap, task, "未找到明确匹配的记忆，请提供关键词。")
                if len(hits)>1:
                    if dialogue32:
                        followup.trace(task, "memory_ambiguous", "memory", len(hits))
                    choices = "；".join(f"{i}. {r['fact_text']}" for i,r in enumerate(hits,1))
                    return direct(snap, task, "请选择要操作的记忆，回复序号或取消。"+choices, ticket)
                reply = await asyncio.to_thread(apply_action, store, scope, ticket, 0, task)
                memory.worker.wake.set()
                if not rest or not reply.startswith("已"):
                    return direct(snap, task, reply)
                snap.update(version=1, pending=None, confirmed_entities=[])
                question, text, history, extract = rest, rest, [], bool(candidates(rest))
                pending = None
        if needs_identification(text):
            # 辨认实物不应走选购、旧机补全或客户事实提取。
            result = await dialogue(text, [], snap, task)
            logger.info("[memory.turn] 设备待辨认 | 跳过记忆与推荐")
            return {**result, "dialogue_state":upgrade(result["dialogue_state"]),
                    "memory_context":[], "memory_extract":False, "memory_control":False,
                    "original_question":text, "original_query":text}
        selection = requirements.request(text,history)
        if selection and getattr(current_query_tuning(),"catalog_mentions",False):
            from app.query_process.dialogue.catalog_mentions import setting_choice
            if setting_choice(text):
                selection = ""
                logger.info("[memory.turn] 设置选项交给手册查询")
        if extract and printers.ONLY_RECORD.search(text):
            return direct(upgrade(snap), task, "好的，只记录这次需求。", extract=True)
        if extract and not selection and not re.search(r"怎么|如何|多少|哪|吗|呢|[?？]|请|推荐|比较|适合|帮我|能否|是否|什么|查|对比|建议|能买吗|怎么选|选一|介绍|给我", text):
            return direct(upgrade(snap), task, "收到，我会在后台整理你提供的客户信息。", extract=True)
    if product:
        updates = await dialogue(text, history, snap, task)
        if not updates.get("answer"):
            question = updates.get("rewritten_query") or question
    else:
        updates = {}
    available = await asyncio.to_thread(store.active, scope, None, 1)
    ids = await memory.engine.recall(scope, question) if available and not updates.get("answer") else []
    rows = await asyncio.to_thread(store.active, scope, ids) if ids else []
    facts = [{"id":r["_id"], "marker":f"M{i}", "text":r["fact_text"], "category":r["category"]}
             for i,r in enumerate(rows,1)]
    if selection:
        # 选购不等待本轮后台写入。客户条件仅用于本地筛选，向 Milvus 只发送切片编号。
        inventory = await asyncio.to_thread(store.active, scope) if available else []
        seen = {m["id"] for m in facts}
        pool = facts + [{"id":r["_id"],"text":r["fact_text"],"category":r["category"]}
                        for r in inventory if r["_id"] not in seen]
        recommendation = await asyncio.to_thread(catalog.reply, text, pool, selection, history)
        if recommendation:
            body, used, citations, names = recommendation
            if dialogue32 and not names and "？" in body:
                followup.trace(task, "selection_conditions", "requirements")
            result = direct(upgrade(snap),task,body,extract=extract)
            return {**result,"memory_control":False,"memory_context":used,
                    "item_names":names,"answer_citations":citations}
        if selection=="previous" and not pending and not snap.get("confirmed_entities"):
            if dialogue32:
                followup.trace(task, "selection_category_missing", "category")
            logger.info("[selection.answer] 无可复用的选购主题 | 仅追问品类")
            return {**direct(upgrade(snap),task,"你想选哪类产品？告诉我主要用途就行，暂时不用提供型号。"),
                    "memory_control":False}
    selected = None if product else lookup.select(question, facts)
    if selected is not None:
        # 纯账本查询可用确定性字段补足语义召回遗漏，不能据此替商品检索选择设备。
        if available:
            inventory = await asyncio.to_thread(store.active, scope)
            known = {m["id"] for m in selected}
            selected.extend(lookup.select(question, [
                {"id":r["_id"],"category":r["category"],"text":r["fact_text"]}
                for r in inventory if r["_id"] not in known]))
        logger.info("[memory.lookup] 召回=%d | 匹配=%d", len(facts), len(selected))
        selected = [{**m, "marker":f"M{i}"} for i,m in enumerate(selected,1)]
        reply = "；".join(m["text"] + " [" + m["marker"] + "]" for m in selected)
        result = direct(upgrade(snap), task, "你之前提到过，" + reply + "。" if reply else "我还没有查到相关的有效记忆。")
        return {**result, "memory_context":selected}
    if not product:
        tuning = current_query_tuning()
        if tuning and tuning.ground_subject:
            owned = []
            if refers_to_device(question) and any(f["category"]=="owned_item" for f in facts):
                # Recall 只返回前几条，不能据此认定客户只有一台。截断时保守追问。
                inventory = await asyncio.to_thread(store.active, scope, None, 101)
                if len(inventory)<=100:
                    returned = {f["id"] for f in facts if f["category"]=="owned_item"}
                    owned = [(r["fact_text"], r["_id"] in returned)
                             for r in inventory if r["category"]=="owned_item"]
            updates = await dialogue(text, history, snap, task, owned=owned)
        else:
            owned = [r["text"] for r in facts if r["category"]=="owned_item"]
            hints = []
            if owned and re.search("之前|买过|原来|那台|那款|上次|家里|在用", question):
                hints = [{"role":"user", "content":"此前自述的在用产品，仅供对齐候选："+"；".join(owned[:3])}]
            updates = await dialogue(text, history+hints, snap, task)
    name = updates.pop("verified_owned_name",None)
    owned_id = supporting_fact(name, facts) if name else None
    if owned_id:
        facts = [{**m,"confirmed_item":name} if m["id"]==owned_id else m for m in facts]
    updates["dialogue_state"] = upgrade(updates["dialogue_state"])
    updates.update(memory_context=facts, memory_extract=extract, memory_control=product,
                   original_question=question, original_query=question)
    if facts:
        plan = updates.get("retrieval_plan", {})
        updates["retrieval_plan"] = {**plan, "enabled_directions":[d for d in plan.get("enabled_directions", [])
                                                                    if d != "web_search"]}
        tuning = current_query_tuning()
        names = updates.get("item_names") or []
        if tuning and tuning.ground_subject:
            updates["memory_comparison"] = bool(owned_id and names == [name]
                                                and open_comparison(question))
        else:
            updates["memory_comparison"] = bool(len(names) == 1 and
                any(f["category"]=="owned_item" for f in facts) and
                open_comparison(question, legacy_old=names[0]))
    logger.info("[memory.turn] 商品确认=%s | 召回有效=%d | 待抽取=%s", product,len(facts),extract)
    return updates
