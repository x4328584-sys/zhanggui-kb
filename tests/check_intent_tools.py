"""轻量意图理解与主体对齐离线验证：所有模型、Milvus 和环境读取均隔离。"""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pymilvus import DataType
from app.lm.answer_utils import AnswerConfig
from app.query_process.agent.prompts.intent import build_intent_messages
from app.query_process.dialogue import alignment as ALIGN, understanding as INTENT
from kb.import_process.item_services import ItemRecognitionConfig, item_collection_schema

SECRET = "PRIVATE_INTENT_FIXTURE"
CONFIG = AnswerConfig("mock-model", "https://example.invalid/v1", "fake-key", timeout=2)
SETTINGS = ItemRecognitionConfig(embedding_backend="bge_m3", bge_model_path="mock-model-path",
    embedding_model="BAAI/bge-m3", embedding_dimension=1024, milvus_uri="http://example.invalid:19530")


def understood(**updates):
    value = {"intent": "product_query", "confidence": 0.9, "rewritten_query": "万用表如何测电压？",
             "item_names": [], "operation": "start", "needs_clarification": False}
    value.update(updates)
    return value


def record(name="UT61E", entity_id="item-A", aliases=()):
    return {"id": "document-1", "item_id": entity_id, "item_name": name, "metadata": {"aliases": list(aliases)}}


def hit(name="UT61E", entity_id="item-A", score=0.9):
    return {"id": "document-1", "entity": record(name, entity_id), "distance": score}


def schema():
    return {"description": item_collection_schema(SETTINGS)["description"], "auto_id": False, "fields": [
        {"name": name, "type": kind, "is_primary": name == "id", "params": {"dim": 1024} if name == "dense" else {}}
        for name, kind in {"id": DataType.VARCHAR, "item_id": DataType.VARCHAR, "item_name": DataType.VARCHAR,
                           "metadata": DataType.JSON, "dense": DataType.FLOAT_VECTOR, "sparse": DataType.SPARSE_FLOAT_VECTOR}.items()
    ]}


@contextmanager
def alignment_environment(queries=(), hits=None):
    client = MagicMock(spec_set=["describe_collection", "list_indexes", "describe_index", "query"])
    client.describe_collection.return_value = schema()
    client.list_indexes.return_value = ["item_dense", "item_sparse"]
    client.describe_index.side_effect = lambda collection, name, **kwargs: {
        "field_name": "dense" if name == "item_dense" else "sparse", "metric_type": "IP"}
    client.query.side_effect = list(queries)
    with patch.object(ALIGN, "load_alignment_config", return_value=(SETTINGS, ALIGN.AlignmentConfig())), \
            patch.object(ALIGN.milvus_client, "get_client", return_value=client), \
            patch.object(ALIGN, "encode_bge_texts", side_effect=lambda texts, settings: {
                "dense": [[0.1] * 1024 for _ in texts], "sparse": [{1: 0.5} for _ in texts]}) as encode, \
            patch.object(ALIGN, "hybrid_search", return_value=hits) as search:
        yield client, encode, search


class UnderstandingTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_schema_and_copy(self):
        value = understood(item_names=["  ＵＴ６１Ｅ  "])
        original = deepcopy(value)
        result = INTENT.validate_understanding(value)
        self.assertEqual(result["item_names"], ["UT61E"])
        self.assertEqual(value, original)
        for changes in ({"extra": "tool"}, {"confidence": True}, {"confidence": float("nan")},
                        {"confidence": 1.01}, {"operation": "execute"}, {"intent": []},
                        {"needs_clarification": "false"}, {"item_names": "UT61E"},
                        {"item_names": ["x"] * 4}, {"item_names": [False]},
                        {"item_names": ["x" * 129]}, {"rewritten_query": "x" * 4001},
                        {"rewritten_query": ""}):
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                INTENT.validate_understanding(understood(**changes))

    def test_context_projection(self):
        state = {"confirmed_entities": [{"name": "UT61E", "token": SECRET}], "arbitrary_internal": SECRET,
                 "pending": {"question": "如何测电压？", "item_names": [], "requested_slot": "item_names",
                             "confirmed_entities": [], "candidates": [{"name": "UT61E+", "query_name": "优利德"}],
                             "clarification_round": 1}}
        history = [{"role": "user", "text": "你好", "api_key": SECRET}] * 20
        before = deepcopy((state, history))
        messages = build_intent_messages("UT61E+", history, state)
        payload = json.loads(messages[1]["content"])
        self.assertEqual(len(payload["recent_history"]), 12)
        self.assertEqual(payload["dialogue_context"]["confirmed_entities"], ["UT61E"])
        self.assertEqual(payload["dialogue_context"]["pending"]["confirmed_entities"], [])
        self.assertNotIn(SECRET, json.dumps(messages))
        self.assertEqual((state, history), before)
        self.assertIn("缺少型号", messages[0]["content"])
        self.assertIn("operation=start", messages[0]["content"])

    async def test_valid_missing_item_is_not_semantic_ambiguity(self):
        with patch.object(INTENT, "load_intent_config", return_value=CONFIG), \
                patch.object(INTENT, "generate_answer", AsyncMock(return_value=json.dumps(understood()))) as generate:
            result = await INTENT.understand_turn("万用表如何测电压？", [], {})
        self.assertFalse(result["needs_clarification"])
        self.assertEqual(result["item_names"], [])
        self.assertEqual(generate.await_count, 1)
        self.assertFalse(generate.call_args.kwargs["is_stream"])

    async def test_format_retry_once_and_no_output_echo(self):
        with patch.object(INTENT, "load_intent_config", return_value=CONFIG), \
                patch.object(INTENT, "generate_answer", AsyncMock(side_effect=[SECRET, json.dumps(understood())])) as generate:
            await INTENT.understand_turn("如何测电压？", [], {})
        self.assertEqual(generate.await_count, 2)
        self.assertNotIn(SECRET, json.dumps(generate.call_args.args[0]))

    async def test_duplicate_keys_invalid_json_and_exhaustion(self):
        duplicate = json.dumps(understood())[:-1] + ', "intent": "help"}'
        for invalid in (duplicate, "```json\n{}\n```", "[]", json.dumps(understood(extra="bad"))):
            with self.subTest(kind=invalid[:5]), patch.object(INTENT, "load_intent_config", return_value=CONFIG), \
                    patch.object(INTENT, "generate_answer", AsyncMock(return_value=invalid)) as generate:
                with self.assertRaisesRegex(ValueError, "连续返回无效结构"):
                    await INTENT.understand_turn("问题", [], {})
                self.assertEqual(generate.await_count, 2)

    async def test_timeout_and_cancellation(self):
        started, released = asyncio.Event(), asyncio.Event()
        async def wait(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                released.set()
        with patch.object(INTENT, "load_intent_config", return_value=SimpleNamespace(timeout=0.01)), \
                patch.object(INTENT, "generate_answer", side_effect=wait):
            with self.assertRaisesRegex(ValueError, "总时间限制"):
                await INTENT.understand_turn("问题", [], {})
        self.assertTrue(released.is_set())
        released.clear()
        started.clear()
        with patch.object(INTENT, "load_intent_config", return_value=CONFIG), \
                patch.object(INTENT, "generate_answer", side_effect=wait):
            task = asyncio.create_task(INTENT.understand_turn("问题", [], {}))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(released.is_set())

    def test_config_fallback_and_redaction(self):
        environment = {"OPENAI_API_BASE": "https://example.invalid/v1", "OPENAI_API_KEY": SECRET,
                       "LLM_DEFAULT_MODEL": "test-shared", "LLM_DEFAULT_TEMPERATURE": "0.2"}
        with patch.object(INTENT, "load_dotenv"), patch.dict(INTENT.os.environ, environment, clear=True):
            config = INTENT.load_intent_config()
            self.assertEqual(config.model, "test-shared")
            self.assertEqual(config.temperature, 0.0)
            with patch.dict(INTENT.os.environ, {"INTENT_LLM_TEMPERATURE": "0.2"}):
                self.assertEqual(INTENT.load_intent_config().temperature, 0.2)
            self.assertNotIn(SECRET, repr(config))
            with patch.dict(INTENT.os.environ, {"INTENT_LLM_MODEL": "test-intent"}):
                self.assertEqual(INTENT.load_intent_config().model, "test-intent")
            with patch.dict(INTENT.os.environ, {"INTENT_LLM_TIMEOUT": "nan"}):
                with self.assertRaises(ValueError):
                    INTENT.load_intent_config()

    async def test_private_content_absent_from_logs(self):
        with self.assertLogs("zhanggui", "DEBUG") as capture, \
                patch.object(INTENT, "load_intent_config", return_value=CONFIG), \
                patch.object(INTENT, "generate_answer", AsyncMock(return_value=SECRET)):
            with self.assertRaises(ValueError):
                await INTENT.understand_turn(SECRET, [{"role": "user", "text": SECRET}], {})
        self.assertNotIn(SECRET, "\n".join(capture.output))


class AlignmentTests(unittest.TestCase):
    def test_empty_and_invalid_no_remote(self):
        with patch.object(ALIGN, "load_alignment_config") as config:
            self.assertEqual(ALIGN.align_item_names([]), {"confirmed_entities": [], "entity_candidates": [], "unresolved_names": []})
            for names in (None, "UT61E", ["x"] * 4, [False], [""], ["x" * 129]):
                with self.assertRaises(ValueError):
                    ALIGN.align_item_names(names)
            config.assert_not_called()

    def test_exact_dedup_and_no_model(self):
        with alignment_environment([[record(), record()]]) as (client, encode, search):
            names = ["UT61E"]
            result = ALIGN.align_item_names(names)
        self.assertEqual(result["confirmed_entities"][0]["entity_id"], "item-A")
        self.assertEqual(result["confirmed_entities"][0]["query_name"], "UT61E")
        self.assertEqual(len(result["confirmed_entities"]), 1)
        self.assertEqual(names, ["UT61E"])
        encode.assert_not_called()
        search.assert_not_called()
        self.assertEqual(client.query.call_args.kwargs["filter"], 'item_name == "UT61E"')

    def test_alias_and_safe_filter(self):
        name = 'UT" \\型号'
        with alignment_environment([[], [record(aliases=[name])]]) as (client, encode, search):
            result = ALIGN.align_item_names([name])
        self.assertEqual(result["confirmed_entities"][0]["name"], "UT61E")
        self.assertEqual(result["confirmed_entities"][0]["query_name"], name)
        expression = client.query.call_args.kwargs["filter"]
        self.assertEqual(expression, 'json_contains(metadata["aliases"], ' + json.dumps(name, ensure_ascii=False) + ')')
        encode.assert_not_called()

    def test_ambiguous_alias_and_saturated_exact(self):
        with alignment_environment([[], [record(aliases=["优利德"]), record("UT61E+", "item-B", ["优利德"])]]) as (_, encode, _):
            result = ALIGN.align_item_names(["优利德"])
        self.assertEqual(len(result["entity_candidates"]), 2)
        self.assertEqual(result["confirmed_entities"], [])
        encode.assert_not_called()
        with alignment_environment([[record()] * ALIGN.EXACT_LIMIT]):
            result = ALIGN.align_item_names(["UT61E"])
        self.assertEqual(result["confirmed_entities"], [])
        self.assertEqual(len(result["entity_candidates"]), 1)

    def test_hybrid_confidence_margin_and_duplicates(self):
        cases = [([hit(score=0.9), hit("UT61E+", "item-B", 0.7)], True),
                 ([hit(score=0.77), hit("UT61E+", "item-B", 0.4)], False),
                 ([hit(score=0.9), hit("UT61E+", "item-B", 0.85)], False),
                 ([hit(score=0.95)] * 3, False), ([hit(score=0.9)], True)]
        for hits, confirmed in cases:
            with self.subTest(confirmed=confirmed, count=len(hits)), alignment_environment([[], []], [hits]):
                result = ALIGN.align_item_names(["优利德61"])
            self.assertEqual(bool(result["confirmed_entities"]), confirmed)
            self.assertEqual(bool(result["entity_candidates"]), not confirmed)
            chosen = (result["confirmed_entities"] or result["entity_candidates"])[0]
            self.assertEqual(chosen["score_type"], "weighted_hybrid")
            self.assertEqual(chosen["query_name"], "优利德61")

    def test_mixed_query_mapping_and_batch_encoding(self):
        with alignment_environment([[record()], [], [], [], []], [[]]) as (_, encode, search):
            search.side_effect = [[[hit("UT61E+", "item-B", 0.9)]], [[]]]
            result = ALIGN.align_item_names(["UT61E", "型号二", "未找到型号"])
        self.assertEqual(encode.call_count, 1)
        self.assertEqual(encode.call_args.args[0], ["型号二", "未找到型号"])
        self.assertEqual([item["query_name"] for item in result["confirmed_entities"]], ["UT61E", "型号二"])
        self.assertEqual(result["unresolved_names"], ["未找到型号"])
        for call in search.call_args_list:
            self.assertEqual(call.args[1], SETTINGS.milvus_collection)
            self.assertIs(call.kwargs["version_settings"], SETTINGS)
            self.assertEqual(call.kwargs["limit"], 3)

    def test_schema_and_model_fingerprint_fail_closed(self):
        for change in ("dimension", "fingerprint", "missing_field", "index"):
            with self.subTest(change=change), alignment_environment([[]]) as (client, encode, search):
                spec = schema()
                if change == "dimension":
                    next(field for field in spec["fields"] if field["name"] == "dense")["params"]["dim"] = 3
                elif change == "fingerprint":
                    spec["description"] = "wrong-model"
                elif change == "missing_field":
                    spec["fields"] = [field for field in spec["fields"] if field["name"] != "item_id"]
                else:
                    client.describe_index.side_effect = lambda *args, **kwargs: {"field_name": "sparse", "metric_type": "BM25"}
                client.describe_collection.return_value = spec
                with self.assertRaises(ValueError):
                    ALIGN.align_item_names(["UT61E"])
                encode.assert_not_called()
                search.assert_not_called()
                client.query.assert_not_called()

    def test_failure_not_reported_as_no_hit(self):
        for response in (None, [], {"data": []}, [[hit(score=float("nan"))]], [[hit(score=1.2)]], [[{}]]):
            with self.subTest(response_type=type(response).__name__), alignment_environment([[], []], response):
                with self.assertRaises(ValueError):
                    ALIGN.align_item_names(["UT"])
        with alignment_environment([[], []], [[]]) as (_, encode, _):
            encode.return_value = {"dense": [], "sparse": []}
            encode.side_effect = None
            with self.assertRaises(ValueError):
                ALIGN.align_item_names(["UT"])

    def test_conflicting_standard_name_and_wrong_filter_result(self):
        for rows, method in (([hit(), hit("UT61E+", "item-A")], "hybrid"),
                             ([record("different")], "exact"), ([record()], "alias")):
            with self.subTest(method=method), self.assertRaises(ValueError):
                ALIGN.normalize_item_entities(rows, "UT61E", method)

    def test_threshold_and_logs(self):
        for value in (True, -0.1, 1.1, float("nan")):
            with self.assertRaises(ValueError):
                ALIGN.AlignmentConfig(min_margin=value)
        with self.assertLogs("zhanggui", "DEBUG") as capture, alignment_environment([[record(SECRET)]]):
            ALIGN.align_item_names([SECRET])
        self.assertNotIn(SECRET, "\n".join(capture.output))


if __name__ == "__main__":
    original_connect = socket.socket.connect
    def offline_connect(sock, address):
        # Windows 的 asyncio socketpair 使用本机回环，不属于外部服务调用。
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return original_connect(sock, address)
        raise AssertionError("离线测试禁止外部网络")
    with patch.object(socket.socket, "connect", new=offline_connect):
        unittest.main(verbosity=2)
