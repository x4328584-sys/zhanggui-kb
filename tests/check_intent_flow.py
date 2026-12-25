"""轻量意图识别离线验收：单一待澄清问题、主体回溯与状态安全。

理解模型、商品对齐与历史存储均使用替身，禁止网络和真实数据库访问。
"""

import asyncio
from copy import deepcopy
import importlib
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
STATE = importlib.import_module("app.query_process.dialogue.state")
ENGINE = importlib.import_module("app.query_process.dialogue.engine")
CHECK = TestCase()
PRIVATE = "PRIVATE_DIALOGUE_TEST"
QUESTION = "这个万用表怎么更换电池？"
PRODUCT = "离线测试万用表 A"


def intent(kind="product_query", *, names=None, query=QUESTION, operation="start", clarify=False):
    return {"intent": kind, "confidence": 0.95, "rewritten_query": query,
            "item_names": list(names or []), "operation": operation, "needs_clarification": clarify}


def entity(identifier="product-a", name=PRODUCT, **extra):
    return {"entity_id": identifier, "name": name, "source": "milvus", "score": 0.93, **extra}


def aligned(*entities, candidates=None, unresolved=None):
    return {"confirmed_entities": list(entities), "entity_candidates": list(candidates or []),
            "unresolved_names": list(unresolved or [])}


async def turn(query, snapshot=None, *, understanding=None, alignment=None, task_id="dialogue-offline-task", history=None):
    snapshot = {} if snapshot is None else snapshot
    history = [] if history is None else history
    before = deepcopy((snapshot, history))
    understand = AsyncMock(return_value=deepcopy(understanding or intent(query=query)))
    align = MagicMock(return_value=deepcopy(alignment or aligned()))
    output = await ENGINE.process_dialogue_turn(query, history, snapshot, task_id,
                                               understand=understand, align=align)
    CHECK.assertEqual((snapshot, history), before)
    CHECK.assertIsInstance(output, dict)
    CHECK.assertEqual(STATE.validate_dialogue_state(output["dialogue_state"]), output["dialogue_state"])
    return output, understand, align


def pending(output):
    return output["dialogue_state"]["pending"]


def clarification(output):
    CHECK.assertEqual(output["intent_status"], "needs_clarification")
    CHECK.assertTrue(output.get("answer") or output.get("clarification_question"))
    CHECK.assertIsInstance(pending(output), dict)


async def missing_product():
    # 问题本身明确，仅缺商品型号；语义澄清标记不代替商品缺失检查。
    output, _, _ = await turn(QUESTION, understanding=intent())
    clarification(output)
    return output


async def ambiguous_product():
    options = [entity(), entity("product-b", "离线测试万用表 B", score=0.92)]
    output, _, _ = await turn("离线测试万用表怎么更换电池？",
        understanding=intent(names=["离线测试万用表"], query=QUESTION),
        alignment=aligned(candidates=options, unresolved=["离线测试万用表"]))
    clarification(output)
    return output, options


def check_empty_snapshot_and_validation():
    initial = STATE.validate_dialogue_state({})
    CHECK.assertEqual(initial["version"], 1)
    CHECK.assertEqual(initial["revision"], 0)
    CHECK.assertIsNone(initial["pending"])
    CHECK.assertEqual(initial["confirmed_entities"], [])
    before = deepcopy(initial)
    copied = STATE.validate_dialogue_state(initial)
    copied["confirmed_entities"].append(entity())
    CHECK.assertEqual(initial, before)
    CHECK.assertEqual(STATE.validate_dialogue_state({**initial, "version": 2})["version"], 2)
    for invalid in (None, [], "bad", {"unknown": 1}, {**initial, "version": 3},
                    {**initial, "version": 2, "pending": {"pending_type": "unknown"}},
                    {**initial, "version": 2, "pending": {"pending_type": "memory", "ids": []}},
                    {**initial, "revision": -1}, {**initial, "revision": True},
                    {**initial, "pending": "bad"}, {**initial, "confirmed_entities": "bad"},
                    {**initial, "frames": []}, {**initial, "slots": {}}):
        with CHECK.assertRaises(ValueError):
            STATE.validate_dialogue_state(invalid)


async def check_missing_product_and_resume():
    first = await missing_product()
    waiting = pending(first)
    CHECK.assertIn("更换电池", waiting["question"])
    CHECK.assertEqual(waiting["requested_slot"], "item_names")
    CHECK.assertGreaterEqual(waiting["clarification_round"], 1)
    snapshot = first["dialogue_state"]
    output, _, align = await turn(PRODUCT, snapshot, task_id="dialogue-second",
        understanding=intent(names=[PRODUCT], query=PRODUCT, operation="continue"), alignment=aligned(entity()))
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["item_names"], [PRODUCT])
    CHECK.assertEqual(output["confirmed_entities"][0]["entity_id"], "product-a")
    CHECK.assertIn("更换电池", output["rewritten_query"])
    CHECK.assertIn(PRODUCT, output["rewritten_query"])
    CHECK.assertIsNone(pending(output))
    CHECK.assertTrue(output["retrieval_plan"]["enabled_directions"])
    CHECK.assertFalse(output.get("answer"))
    align.assert_called_once()
    # 已给型号但没讲清问题时，先保存型号；补充问题不能反过来丢失该型号。
    vague, _, vague_align = await turn(PRODUCT + "，帮我看看",
        understanding=intent(names=[PRODUCT], query=PRODUCT + "，帮我看看", clarify=True))
    clarification(vague)
    CHECK.assertEqual(pending(vague)["requested_slot"], "question")
    CHECK.assertEqual(pending(vague)["item_names"], [PRODUCT])
    vague_align.assert_not_called()
    clarified, _, question_align = await turn("怎么更换电池？", vague["dialogue_state"],
        task_id="dialogue-question-supplement",
        understanding=intent(query="怎么更换电池？", operation="continue"), alignment=aligned(entity()))
    CHECK.assertEqual(clarified["intent_status"], "clear")
    CHECK.assertEqual(clarified["item_names"], [PRODUCT])
    CHECK.assertIn("更换电池", clarified["rewritten_query"])
    question_align.assert_called_once_with([PRODUCT])


async def check_direct_product_and_controlled_names():
    alias = "测试表A"
    output, _, align = await turn("测试表A怎么更换电池？",
        understanding=intent(names=[alias], query="测试表A怎么更换电池？"), alignment=aligned(entity(query_name=alias)))
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["item_names"], [PRODUCT])
    CHECK.assertEqual(output["dialogue_state"]["confirmed_entities"][0]["name"], PRODUCT)
    CHECK.assertEqual(output["confirmed_entities"][0]["entity_id"], "product-a")
    CHECK.assertNotEqual(output["item_names"], [alias])
    CHECK.assertIsNone(pending(output))
    CHECK.assertTrue(align.called)


async def check_candidate_selection():
    first, options = await ambiguous_product()
    saved = deepcopy(pending(first)["candidates"])
    CHECK.assertEqual([candidate["entity_id"] for candidate in saved], [item["entity_id"] for item in options])
    output, _, align = await turn("第一个", first["dialogue_state"], task_id="dialogue-selection",
        understanding=intent(query="第一个", operation="continue"))
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["confirmed_entities"][0]["entity_id"], options[0]["entity_id"])
    CHECK.assertEqual(output["item_names"], [options[0]["name"]])
    CHECK.assertIn("更换电池", output["rewritten_query"])
    CHECK.assertIsNone(pending(output))
    align.assert_not_called()
    # 列表外编号不能绑定任何主体，更不能把它当成新的无范围检索。
    output, _, _ = await turn("第三个", first["dialogue_state"], task_id="dialogue-out-of-range",
        understanding=intent(query="第三个", operation="continue", clarify=True))
    CHECK.assertEqual(output["intent_status"], "needs_clarification")
    CHECK.assertFalse(output.get("confirmed_entities"))


async def check_multiple_products_do_not_broaden_search():
    first_name, second_name = "测试别名A", "测试别名B"
    options = [entity("product-b1", "测试标准B1", query_name=second_name),
               entity("product-b2", "测试标准B2", query_name=second_name)]
    first, _, _ = await turn("比较测试别名A和测试别名B的电压范围",
        understanding=intent(names=[first_name, second_name], query="比较两款产品的电压范围"),
        alignment=aligned(entity(query_name=first_name), candidates=options, unresolved=[second_name]))
    clarification(first)
    CHECK.assertEqual(first["item_names"], [PRODUCT])
    CHECK.assertEqual(len(pending(first)["confirmed_entities"]), 1)
    output, _, align = await turn("第二个", first["dialogue_state"], task_id="dialogue-multiple-select")
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["item_names"], [PRODUCT, "测试标准B2"])
    CHECK.assertEqual([row["entity_id"] for row in output["confirmed_entities"]], ["product-a", "product-b2"])
    CHECK.assertIsNone(pending(output))
    align.assert_not_called()


async def check_partial_product_reply_preserves_confirmed_side():
    first_name, unresolved_name, replacement_name = "测试别名A", "未知型号B", "测试标准B"
    confirmed_a = entity(query_name=first_name)
    first, _, first_align = await turn("比较测试别名A和未知型号B的电压范围",
        understanding=intent(names=[first_name, unresolved_name], query="比较两款产品的电压范围"),
        alignment=aligned(confirmed_a, unresolved=[unresolved_name]))
    clarification(first)
    first_align.assert_called_once_with([first_name, unresolved_name])
    CHECK.assertEqual(pending(first)["item_names"], [first_name, unresolved_name])
    CHECK.assertEqual(pending(first)["confirmed_entities"], [confirmed_a])

    output, _, second_align = await turn(replacement_name, first["dialogue_state"],
        task_id="dialogue-multiple-supplement",
        understanding=intent(names=[replacement_name], query=replacement_name, operation="continue"),
        alignment=aligned(entity("product-b", replacement_name)))
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["item_names"], [PRODUCT, replacement_name])
    CHECK.assertEqual(output["confirmed_entities"][0], confirmed_a)
    CHECK.assertEqual([row["entity_id"] for row in output["confirmed_entities"]], ["product-a", "product-b"])
    CHECK.assertIn("电压范围", output["rewritten_query"])
    CHECK.assertIsNone(pending(output))
    # 只替换未解决的 B：已确认 A 不重新查询，旧 B 别名也不留在最终过滤名单。
    second_align.assert_called_once_with([replacement_name])
    CHECK.assertNotIn(unresolved_name, output["item_names"])
    CHECK.assertEqual(output["dialogue_state"]["confirmed_entities"], output["confirmed_entities"])
    # B/C 同时未解决时，单个新型号无法定位替换项，不能把另一项静默删掉。
    unknown_c = "未知型号C"
    three, _, _ = await turn("比较三款产品的电压范围",
        understanding=intent(names=[first_name, unresolved_name, unknown_c], query="比较三款产品的电压范围"),
        alignment=aligned(confirmed_a, unresolved=[unresolved_name, unknown_c]))
    clarification(three)
    incomplete, _, incomplete_align = await turn(replacement_name, three["dialogue_state"],
        task_id="dialogue-multiple-incomplete",
        understanding=intent(names=[replacement_name], query=replacement_name, operation="continue"))
    clarification(incomplete)
    CHECK.assertEqual(pending(incomplete)["item_names"], [first_name, unresolved_name, unknown_c])
    CHECK.assertEqual(pending(incomplete)["confirmed_entities"], [confirmed_a])
    CHECK.assertIn("一次性", incomplete["clarification_question"])
    incomplete_align.assert_not_called()
    replacement_c = "测试标准C"
    completed, _, completed_align = await turn(replacement_name + "和" + replacement_c,
        incomplete["dialogue_state"], task_id="dialogue-multiple-completed",
        understanding=intent(names=[replacement_name, replacement_c], operation="continue"),
        alignment=aligned(entity("product-b", replacement_name), entity("product-c", replacement_c)))
    CHECK.assertEqual(completed["intent_status"], "clear")
    CHECK.assertEqual(completed["item_names"], [PRODUCT, replacement_name, replacement_c])
    completed_align.assert_called_once_with([replacement_name, replacement_c])


async def check_new_topic_replaces_pending():
    first = await missing_product()
    faq = "RRF和Rerank有什么区别？"
    output, _, align = await turn(faq, first["dialogue_state"], task_id="dialogue-faq",
        understanding=intent("knowledge_query", query=faq, operation="start"))
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertIn("RRF", output["rewritten_query"])
    CHECK.assertEqual(output["item_names"], [])
    CHECK.assertIsNone(pending(output))
    CHECK.assertNotIn("更换电池", output["rewritten_query"])
    align.assert_not_called()
    resumed, _, _ = await turn("继续", first["dialogue_state"], task_id="dialogue-resume",
        understanding=intent("resume", query="继续", operation="resume"))
    clarification(resumed)
    CHECK.assertIn("更换电池", pending(resumed)["question"])


async def check_smalltalk_keeps_pending():
    first = await missing_product()
    for kind, query in (("greet", "你好"), ("help", "你能做什么")):
        output, _, align = await turn(query, first["dialogue_state"], task_id="dialogue-" + kind,
            understanding=intent(kind, query=query, operation="reply"))
        CHECK.assertTrue(output.get("answer"))
        CHECK.assertEqual(pending(output), pending(first))
        CHECK.assertFalse(output.get("item_names"))
        align.assert_not_called()


async def check_cancel_and_empty_resume():
    first = await missing_product()
    output, _, align = await turn("取消", first["dialogue_state"], task_id="dialogue-cancel",
        understanding=intent("cancel", query="取消", operation="cancel"))
    CHECK.assertTrue(output.get("answer"))
    CHECK.assertIsNone(pending(output))
    CHECK.assertEqual(output["dialogue_state"]["confirmed_entities"], [])
    align.assert_not_called()
    for kind, query in (("resume", "继续"), ("cancel", "取消"), ("goodbye", "再见")):
        output, _, align = await turn(query, understanding=intent(kind, query=query, operation=kind if kind != "goodbye" else "reply"))
        CHECK.assertTrue(output.get("answer"))
        CHECK.assertIsNone(pending(output))
        align.assert_not_called()


async def check_confirmed_reference_and_new_product():
    first, _, _ = await turn("这台测试表怎么更换电池？", understanding=intent(names=[PRODUCT]),
                             alignment=aligned(entity()))
    output, _, align = await turn("它支持测电流吗？", first["dialogue_state"], task_id="dialogue-reference",
        understanding=intent(query="它支持测电流吗？", operation="continue"))
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["item_names"], [PRODUCT])
    CHECK.assertIn("测电流", output["rewritten_query"])
    CHECK.assertEqual(output["confirmed_entities"][0]["entity_id"], "product-a")
    align.assert_not_called()
    usage, usage_understand, usage_align = await turn("怎么使用", first["dialogue_state"],
        task_id="dialogue-product-usage",
        understanding=intent(query="这款万用表怎么使用？", operation="continue"))
    CHECK.assertEqual(usage["intent_status"], "clear")
    CHECK.assertEqual(usage["item_names"], [PRODUCT])
    CHECK.assertFalse(usage.get("answer"))
    usage_understand.assert_awaited_once()
    usage_align.assert_not_called()
    other = "离线测试万用表 B"
    output, _, _ = await turn("离线测试万用表 B如何校准？", first["dialogue_state"], task_id="dialogue-new-product",
        understanding=intent(names=[other], query="离线测试万用表 B如何校准？", operation="start"),
        alignment=aligned(entity("product-b", other)))
    CHECK.assertEqual(output["item_names"], [other])
    CHECK.assertNotIn(PRODUCT, output["rewritten_query"])
    faq, _, _ = await turn("什么是向量数据库？", first["dialogue_state"], task_id="dialogue-new-topic",
        understanding=intent("knowledge_query", query="什么是向量数据库？", operation="start"))
    CHECK.assertEqual(faq["item_names"], [])
    CHECK.assertEqual(faq["confirmed_entities"], [])
    CHECK.assertNotIn(PRODUCT, faq["rewritten_query"])


async def check_clarification_cap():
    first = await missing_product()
    current, questions = first, 1
    for index in range(1, 7):
        current, _, _ = await turn("还是不知道", current["dialogue_state"], task_id=f"dialogue-unclear-{index}",
            understanding=intent(query="还是不知道", operation="continue", clarify=True))
        if current["intent_status"] == "needs_clarification":
            questions += 1
        if pending(current) is None:
            break
    CHECK.assertIsNone(pending(current))
    CHECK.assertLessEqual(questions, 3)
    CHECK.assertTrue(current.get("answer"))
    CHECK.assertFalse(current.get("confirmed_entities"))


async def check_corrupt_pending_and_low_confidence():
    first = await missing_product()
    base = first["dialogue_state"]
    for changes in ({"requested_slot": "unknown"}, {"clarification_round": 0}, {"clarification_round": 4},
                    {"candidates": ["invalid"]}, {"unexpected": "field"}):
        corrupted = deepcopy(base)
        corrupted["pending"].update(changes)
        with CHECK.assertRaises(ValueError):
            STATE.validate_dialogue_state(corrupted)
    low_confidence = {**intent("knowledge_query", query="那个怎么弄"), "confidence": 0.2}
    output, _, align = await turn("那个怎么弄", understanding=low_confidence)
    clarification(output)
    CHECK.assertEqual(output["item_names"], [])
    align.assert_not_called()


async def check_failures_leave_input_unchanged():
    snapshot = (await missing_product())["dialogue_state"]
    history = [{"role": "user", "content": PRIVATE + "_历史"}]
    before = deepcopy((snapshot, history))
    with CHECK.assertRaises(RuntimeError):
        await ENGINE.process_dialogue_turn(PRIVATE + "_问题", history, snapshot, "dialogue-failure",
            understand=AsyncMock(side_effect=RuntimeError(PRIVATE + "_秘密")), align=MagicMock())
    CHECK.assertEqual((snapshot, history), before)
    with CHECK.assertRaises(RuntimeError):
        await ENGINE.process_dialogue_turn(PRODUCT, history, snapshot, "dialogue-align-failure",
            understand=AsyncMock(return_value=intent(names=[PRODUCT], query=PRODUCT, operation="continue")),
            align=MagicMock(side_effect=RuntimeError(PRIVATE + "_秘密")))
    CHECK.assertEqual((snapshot, history), before)


async def check_safe_logs():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as captured:
        await turn(PRIVATE + "_问题", understanding=intent(query=PRIVATE + "_问题", clarify=True))
        with CHECK.assertRaises(RuntimeError):
            await ENGINE.process_dialogue_turn(PRIVATE + "_问题", [], {}, "dialogue-log-failure",
                understand=AsyncMock(side_effect=RuntimeError(PRIVATE + "_秘密")), align=MagicMock())
    logs = "\n".join(captured.output)
    CHECK.assertIn("[process_dialogue_turn] 开始", logs)
    CHECK.assertIn("[process_dialogue_turn] 完成", logs)
    CHECK.assertIn("耗时=", logs)
    CHECK.assertIn("异常类型=RuntimeError", logs)
    CHECK.assertNotIn(PRIVATE, logs)


def node_input(query=QUESTION, **updates):
    value = {"session_id": "intent-node-session", "task_id": "intent-node-task",
             "original_question": query, "chat_history": [], "dialogue_state": {},
             "query_node_trace": [], "answer": PRIVATE + "_旧答案",
             "answer_citations": [{"evidence_id": "stale", "file_title": "stale", "source_type": "web"}],
             "image_urls": ["https://example.invalid/stale.png"]}
    value.update(updates)
    return value


async def check_real_node_local_update():
    node = importlib.import_module("kb.query_process.node_item_name_confirm")
    understanding = importlib.import_module("app.query_process.dialogue.understanding")
    alignment = importlib.import_module("app.query_process.dialogue.alignment")
    initial = node_input("测试表A怎么更换电池？")
    before = deepcopy(initial)
    with patch.object(understanding, "understand_turn", return_value=intent(names=["测试表A"])), \
         patch.object(alignment, "align_item_names", return_value=aligned(entity(query_name="测试表A"))), \
         patch.object(node, "persist_confirmation_history", return_value=False):
        output = await node.node_item_name_confirm(initial)
    CHECK.assertEqual(initial, before)
    CHECK.assertEqual(output["query_node_trace"], ["node_item_name_confirm"])
    CHECK.assertEqual(output["intent_status"], "clear")
    CHECK.assertEqual(output["item_names"], [PRODUCT])
    CHECK.assertEqual(output["answer"], "")
    CHECK.assertEqual(output["answer_citations"], [])
    CHECK.assertEqual(output["image_urls"], [])
    CHECK.assertNotIn("session_id", output)
    CHECK.assertNotIn("original_question", output)
    CHECK.assertNotIn(PRIVATE + "_旧答案", json.dumps(output, ensure_ascii=False))


async def check_real_graph_complete_and_shortcuts():
    from kb.query_process.main_graph import build_query_graph
    from kb.query_process.registry import get_query_node_registry

    node = importlib.import_module("kb.query_process.node_item_name_confirm")
    understanding = importlib.import_module("app.query_process.dialogue.understanding")
    alignment = importlib.import_module("app.query_process.dialogue.alignment")
    names = {"node_item_name_confirm", "node_search_embedding", "node_search_embedding_hyde",
             "node_query_kg", "node_web_search_mcp", "node_rrf", "node_rerank", "node_answer_output"}
    registry = get_query_node_registry()
    CHECK.assertEqual(set(registry), names | {"node_query_plan", "node_execute_query_plan"})

    def fixture(name):
        def execute(_):
            return {"query_node_trace": [name]}
        return execute

    for name in names - {"node_item_name_confirm", "node_answer_output"}:
        registry[name] = fixture(name)

    async def answer_fixture(value):
        return {"query_node_trace": ["node_answer_output"],
                "answer": value.get("answer") or "离线检索回答",
                "answer_status": "needs_clarification" if value.get("intent_status") == "needs_clarification" else "generated"}

    registry["node_answer_output"] = answer_fixture
    with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
        graph = build_query_graph()
    for query, extracted, alignment_result, expected in (
        ("测试表A怎么更换电池？", intent(names=["测试表A"]), aligned(entity(query_name="测试表A")), names),
        ("你好", intent("greet", query="你好", operation="reply"), aligned(), {"node_item_name_confirm", "node_answer_output"}),
        (QUESTION, intent(clarify=True), aligned(), {"node_item_name_confirm", "node_answer_output"}),
    ):
        initial = node_input(query)
        before = deepcopy(initial)
        with patch.object(understanding, "understand_turn", return_value=extracted), \
             patch.object(alignment, "align_item_names", return_value=alignment_result), \
             patch.object(node, "persist_confirmation_history", return_value=False):
            output = await asyncio.wait_for(graph.ainvoke(initial), timeout=5)
        trace = output["query_node_trace"]
        CHECK.assertEqual(set(trace), expected)
        CHECK.assertEqual(len(trace), len(expected))
        CHECK.assertEqual(trace[0], "node_item_name_confirm")
        CHECK.assertEqual(trace[-1], "node_answer_output")
        CHECK.assertEqual(initial, before)
        CHECK.assertNotIn(PRIVATE + "_旧答案", output["answer"])
        if expected == names:
            for upstream, downstream in (("node_search_embedding", "node_rrf"),
                ("node_search_embedding_hyde", "node_rrf"), ("node_query_kg", "node_rrf"),
                ("node_web_search_mcp", "node_rerank"), ("node_rrf", "node_rerank"),
                ("node_rerank", "node_answer_output")):
                CHECK.assertLess(trace.index(upstream), trace.index(downstream))


async def main():
    checks = (
        ("缺少型号追问、保存原问题、补型号后恢复检索", check_missing_product_and_resume),
        ("直接商品问答与程序对齐的标准名称", check_direct_product_and_controlled_names),
        ("歧义候选序号选择、候选身份稳定与越界拒绝", check_candidate_selection),
        ("多商品部分命中必须澄清、候选确认后才允许检索", check_multiple_products_do_not_broaden_search),
        ("多商品补型号只替换未解决侧、保留已确认主体", check_partial_product_reply_preserves_confirmed_side),
        ("明确新问题替换待澄清问题及继续重述追问", check_new_topic_replaces_pending),
        ("问候帮助短路且保留待澄清问题", check_smalltalk_keeps_pending),
        ("取消清理待确认和主体及空状态继续/告别", check_cancel_and_empty_resume),
        ("已确认主体指代回溯及新主题商品隔离", check_confirmed_reference_and_new_product),
        ("最多三次澄清后结束本次追问", check_clarification_cap),
        ("损坏pending严格拒绝及低置信度不检索", check_corrupt_pending_and_low_confidence),
        ("理解或对齐失败不修改输入快照与历史", check_failures_leave_input_unchanged),
        ("成功失败日志生命周期及问题异常原文脱敏", check_safe_logs),
        ("真实意图节点局部更新、旧答案图片清空且输入不变", check_real_node_local_update),
        ("真实八节点主图完整召回路线及问候/澄清短路", check_real_graph_complete_and_shortcuts),
    )
    with patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as net, \
         patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw:
        check_empty_snapshot_and_validation()
        print("PASS: 空快照初始化、严格字段校验和深复制")
        for title, check in checks:
            await check()
            print("PASS:", title)
        net.assert_not_called()
        raw.assert_not_called()
    print("PASS groups:", len(checks) + 1)


if __name__ == "__main__":
    asyncio.run(main())
