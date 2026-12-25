"""Offline contract tests for the five real RAGAS metrics. No service or model weights needed."""

import asyncio
from contextlib import ExitStack
import io
import json
import logging
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import Mock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.eval import judge


def fake_completion(request):
    prompt = json.loads(request.content)["messages"][0]["content"]
    schema, _ = json.JSONDecoder().raw_decode(prompt.split("as specified in JSON Schema:\n", 1)[1])
    fact = {"statement": "示例牌是蓝色的。", "reason": "合成夹具"}
    outputs = {
        "StatementGeneratorOutput": {"statements": [fact["statement"]]},
        "NLIStatementOutput": {"statements": [dict(fact, verdict=1)]},
        "ResponseRelevanceOutput": {"question": "示例牌是什么颜色？", "noncommittal": 0},
        "Verification": {"reason": "合成夹具", "verdict": 1},
        "ContextRecallClassifications": {"classifications": [dict(fact, attributed=1)]},
        "ClassificationWithReason": {"TP": [fact], "FP": [], "FN": []},
    }
    return httpx.Response(200, json={
        "id": "mock", "object": "chat.completion", "created": 1, "model": "offline-fixture",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(outputs[schema["title"]], ensure_ascii=False)}}],
    })


class JudgeTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.dict(os.environ, {
            "EVAL_LLM_BASE_URL": "https://invalid.test/v1",
            "EVAL_LLM_MODEL": "offline-fixture",
            "EVAL_LLM_API_KEY": "fake-key-never-used",
        }, clear=True))
        stack.enter_context(patch.object(judge, "load_dotenv"))
        native_connect = socket.socket.connect
        self.external_connect = Mock(side_effect=AssertionError("external network disabled"))
        def loopback_only(sock, address):
            if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
                return native_connect(sock, address)
            return self.external_connect(address)
        stack.enter_context(patch.object(socket.socket, "connect", loopback_only))

    def test_real_metrics_mock_transport_and_embeddings(self):
        judge._privacy_settings()
        import ragas.llms  # Resolve third-party types before patching the constructor
        from langchain_openai import ChatOpenAI

        transport = httpx.MockTransport(fake_completion)
        with httpx.Client(transport=transport) as sync_http:
            async_http = httpx.AsyncClient(transport=transport)
            self.addCleanup(lambda: asyncio.run(async_http.aclose()))
            def make_client(**kwargs):
                return ChatOpenAI(**kwargs, http_client=sync_http, http_async_client=async_http)

            with patch("langchain_openai.ChatOpenAI", side_effect=make_client):
                llm, embeddings, metrics = judge.step_1_init_eval_components()
            sample = {"question": "示例牌是什么颜色？", "ground_truth": "示例牌是蓝色的。"}
            dataset = judge.step_4_build_dataset([sample], {"answer": [sample["ground_truth"]],
                                                            "contexts": [[sample["ground_truth"]]]})
            with patch.object(judge, "encode_bge_texts",
                              side_effect=lambda texts, _: {"dense": [[1., 0.] for __ in texts]}) as encode:
                result = judge.step_5_run_ragas_evaluation(dataset, metrics, llm, embeddings, 2)
            frame = result.to_pandas()
            self.assertEqual([m.name for m in metrics], ["faithfulness", "answer_relevancy",
                             "context_precision", "context_recall", "answer_correctness"])
            for metric in metrics:
                self.assertAlmostEqual(frame.loc[0, metric.name], 1)
            self.assertTrue(encode.called)
            self.assertEqual(frame.loc[0, "user_input"], sample["question"])
            self.external_connect.assert_not_called()

    def test_dataset_alignment(self):
        sample = {"question": "q", "ground_truth": "a"}
        with self.assertRaises(ValueError):
            judge.step_4_build_dataset([sample], {"answer": [], "contexts": [[]]})
        with self.assertRaises(ValueError):
            judge.step_4_build_dataset([sample], {"answer": [""], "contexts": ["bad"]})
        ds = judge.step_4_build_dataset([sample], {"answer": [""], "contexts": [[]]})
        self.assertEqual(ds[0], {"question": "q", "answer": "", "contexts": [], "ground_truth": "a"})

    def test_embedding_shape_and_limits(self):
        adapter = judge.ProjectBGEEmbeddings()
        self.assertEqual(adapter.embed_documents([]), [])
        with patch.object(judge, "encode_bge_texts", return_value={"dense": [[1.], [2.]]}) as encode:
            self.assertEqual(adapter.embed_documents([" ", "z" * 3000]), [[1.], [2.]])
        values, settings = encode.call_args.args
        self.assertEqual(values, ["[EMPTY]", "z" * 1800])
        self.assertGreaterEqual(settings.bge_max_length, 2048)
        self.assertEqual(judge.load_item_config().bge_max_length, 512)

    def test_signature_excludes_secrets(self):
        signature = judge.judge_config_signature()
        self.assertEqual(signature["model"], "offline-fixture")
        self.assertNotIn("fake-key", str(signature))
        self.assertNotIn("invalid.test", str(signature))
        self.assertEqual(os.environ["RAGAS_DO_NOT_TRACK"], "true")
        self.assertEqual(os.environ["LANGSMITH_TRACING"], "false")

    def test_sdk_failure_records_only_metadata(self):
        child = logging.getLogger("ragas.executor")
        stream = io.StringIO()
        sink = logging.StreamHandler(stream)
        child.addHandler(sink)
        self.addCleanup(child.removeHandler, sink)
        with self.assertLogs("zhanggui", level="WARNING") as logs, judge._quiet_judge_sdks():
            child.error("Exception raised in Job[%s]: %s(%s)", 3, "ValueError", "private-payload")
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("private-payload", str(logs.output) + stream.getvalue())


if __name__ == "__main__":
    unittest.main()
