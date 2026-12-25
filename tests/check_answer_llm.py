"""答案 LLM 工具离线验收：MockTransport 模拟响应，不读取真实密钥或访问网络。"""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
import inspect
import json
from pathlib import Path
import socket
import sys
from unittest import TestCase
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from app.lm import answer_utils as TOOL

CHECK = TestCase()
PRIVATE = "PRIVATE_ANSWER_FIXTURE"
CONFIG = TOOL.AnswerConfig("qwen-test", "https://example.invalid/v1", PRIVATE + "_key", timeout=5)
MESSAGES = [{"role": "system", "content": PRIVATE + "_system"},
            {"role": "user", "content": PRIVATE + "_question"}]
CLIENT = httpx.AsyncClient


class FakeStream(httpx.AsyncByteStream):
    def __init__(self, parts=(), *, error=None, wait=False):
        self.parts, self.error, self.wait = list(parts), error, wait
        self.closed = False
        self.entered = asyncio.Event()

    async def __aiter__(self):
        self.entered.set()
        for part in self.parts:
            yield part.encode() if isinstance(part, str) else part
        if self.error is not None:
            raise self.error
        if self.wait:
            await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def data(value):
    return "data: " + json.dumps(value, ensure_ascii=False) + "\n\n"


def chunk(content=None, finish=None, **delta):
    if content is not None:
        delta["content"] = content
    return data({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})


def complete(content="complete answer", finish="stop", **message):
    return {"choices": [{"finish_reason": finish, "message": {
        "role": "assistant", "content": content, **message}}]}


def sse(stream):
    return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, stream=stream)


@contextmanager
def transport(handler):
    clients = []

    def factory(**kwargs):
        CHECK.assertFalse(kwargs["follow_redirects"])
        CHECK.assertIsInstance(kwargs["timeout"], httpx.Timeout)
        client = CLIENT(transport=httpx.MockTransport(handler), **kwargs)
        clients.append(client)
        return client

    with patch.object(TOOL.httpx, "AsyncClient", side_effect=factory):
        yield clients
    CHECK.assertTrue(all(client.is_closed for client in clients))


async def check_meter():
    from app.query_process.manual_metrics import observe, current
    sent = []

    def handler(request):
        sent.append(json.loads(request.content).get("stream_options"))
        return sse(FakeStream([chunk(role="assistant"),chunk("正文"),chunk(finish="stop"),
            data(dict(choices=[],usage=dict(prompt_tokens=123,completion_tokens=2))),
            "data: [DONE]\n\n"]))

    with CHECK.assertLogs("zhanggui", level="INFO") as logs, transport(handler):
        for started,usage in [(False,True),(True,False),(True,True)]:
            with observe("p27-manual",request_usage=usage) as meter:
                if started:
                    meter.mark("model_start_ms")
                result = await TOOL.generate_answer(MESSAGES,is_stream=True,config=CONFIG)
                CHECK.assertEqual(result,"正文")
                CHECK.assertEqual(sent[-1], {"include_usage":True} if started and usage else None)
                CHECK.assertEqual("model_first_ms" in meter.values, started)
                CHECK.assertEqual(meter.values.get("prompt_tokens"),123 if started else None)
            CHECK.assertIsNone(current.get())
        with CHECK.assertRaises(RuntimeError), observe("p27-manual"):
            raise RuntimeError(PRIVATE)
        CHECK.assertIsNone(current.get())
    CHECK.assertNotIn(PRIVATE, str(logs.output))


def check_config():
    rendered = repr(CONFIG)
    for hidden in (CONFIG.model, CONFIG.base_url, CONFIG.api_key):
        CHECK.assertNotIn(hidden, rendered)
    with CHECK.assertRaises(FrozenInstanceError):
        CONFIG.timeout = 10
    for updates in (
        {"model": ""}, {"api_key": ""}, {"api_key": "has space"},
        {"base_url": "file:///private"}, {"base_url": "https://user:secret@example.invalid/v1"},
        {"base_url": "https://example.invalid/v1?signature=secret"},
        {"base_url": "https://example.invalid:bad/v1"},
        {"temperature": float("nan")}, {"temperature": float("inf")},
        {"temperature": True}, {"timeout": 0}, {"timeout": float("inf")},
        {"max_tokens": 0}, {"max_tokens": True}, {"max_chars": 12001},
        {"max_attempts": 0}, {"max_attempts": True},
    ):
        with CHECK.assertRaises(ValueError):
            replace(CONFIG, **updates)


def check_env():
    shared = {"OPENAI_API_BASE": CONFIG.base_url, "OPENAI_API_KEY": CONFIG.api_key,
              "LLM_DEFAULT_MODEL": CONFIG.model, "LLM_DEFAULT_TEMPERATURE": "0.2"}
    with patch.object(TOOL, "load_dotenv") as dotenv, patch.dict(TOOL.os.environ, shared, clear=True):
        loaded = TOOL.load_answer_config()
        CHECK.assertEqual((loaded.model, loaded.temperature, loaded.max_tokens, loaded.max_chars),
                          (CONFIG.model, 0.2, 2048, 12000))
        dotenv.assert_called_once_with(TOOL.ROOT / ".env", override=False)
    with patch.object(TOOL, "load_dotenv"), patch.dict(TOOL.os.environ, {
        **shared, "ANSWER_LLM_MODEL": "other", "ANSWER_LLM_BASE_URL": "https://example.invalid/other",
        "ANSWER_LLM_API_KEY": "other-key", "ANSWER_LLM_TEMPERATURE": "0.5", "ANSWER_LLM_TIMEOUT": "10",
        "ANSWER_LLM_MAX_TOKENS": "64", "ANSWER_LLM_MAX_CHARS": "200", "ANSWER_LLM_MAX_ATTEMPTS": "1",
    }, clear=True):
        loaded = TOOL.load_answer_config()
        CHECK.assertEqual((loaded.model, loaded.temperature, loaded.timeout, loaded.max_tokens,
                           loaded.max_chars, loaded.max_attempts), ("other", 0.5, 10, 64, 200, 1))
    with patch.object(TOOL, "load_dotenv"), patch.dict(TOOL.os.environ, {
        **shared, "ANSWER_LLM_MODEL": " ", "ANSWER_LLM_TIMEOUT": " "}, clear=True):
        CHECK.assertEqual(TOOL.load_answer_config().model, CONFIG.model)
    with patch.object(TOOL, "load_dotenv"), patch.dict(TOOL.os.environ, {
        **shared, "ANSWER_LLM_MAX_TOKENS": PRIVATE}, clear=True):
        with CHECK.assertRaises(ValueError) as caught:
            TOOL.load_answer_config()
        CHECK.assertNotIn(PRIVATE, str(caught.exception))


async def check_inputs():
    with patch.object(TOOL, "_read_answer_once", new=AsyncMock(side_effect=AssertionError("No call"))) as call:
        for messages in (None, [], [{}], [{"role": [], "content": "x"}],
                         [{"role": "tool", "content": "x"}], [{"role": "user", "content": " "}],
                         [{"role": "user", "content": "x" * 128001}]):
            with CHECK.assertRaises(ValueError):
                await TOOL.generate_answer(messages, is_stream=False, config=CONFIG)
        for options in ({"is_stream": 1}, {"is_stream": True, "emit_delta": 1},
                        {"is_stream": False, "config": object()}):
            with CHECK.assertRaises(ValueError):
                await TOOL.generate_answer(MESSAGES, **{"config": CONFIG, **options})
        call.assert_not_awaited()


async def check_nonstream():
    calls, outputs = [], []

    async def handler(request):
        calls.append(request)
        return httpx.Response(200, json=complete(" answer with spaces ", reasoning_content=PRIVATE))

    async def emit(text):
        outputs.append(text)

    messages = deepcopy(MESSAGES)
    with transport(handler):
        result = await TOOL.generate_answer(messages, is_stream=False, emit_delta=emit, config=CONFIG)
    CHECK.assertEqual(result, " answer with spaces ")
    CHECK.assertEqual(messages, MESSAGES)
    CHECK.assertEqual(outputs, [])
    CHECK.assertEqual(len(calls), 1)
    payload = json.loads(calls[0].content)
    CHECK.assertEqual(str(calls[0].url), CONFIG.base_url + "/chat/completions")
    CHECK.assertEqual(calls[0].headers["authorization"], "Bearer " + CONFIG.api_key)
    CHECK.assertEqual(payload["messages"], MESSAGES)
    CHECK.assertFalse(payload["stream"])
    CHECK.assertFalse(payload["enable_thinking"])
    CHECK.assertEqual((payload["n"], payload["max_tokens"]), (1, CONFIG.max_tokens))


async def check_nonstream_failures():
    values = (complete(""), complete(" "), complete("x", "length"), complete("x", "tool_calls"),
              complete("x", tool_calls=[{"function": PRIVATE}]), complete("x", refusal=PRIVATE),
              complete("x", role="user"), complete([{"type": "text", "text": "x"}]),
              complete("<think>hidden</think>answer"), complete("x" * 129), {"error": PRIVATE},
              {"choices": []}, {"choices": [None]}, [])
    for value in values:
        calls = []
        stream = FakeStream([json.dumps(value)])

        async def handler(request):
            calls.append(request)
            return httpx.Response(200, stream=stream)

        with transport(handler), CHECK.assertRaises(ValueError):
            await TOOL.generate_answer(MESSAGES, is_stream=False, config=replace(CONFIG, max_chars=128))
        CHECK.assertEqual(len(calls), 1)
        CHECK.assertTrue(stream.closed)
    for body in (b"not json", b"\xff"):
        stream = FakeStream([body])
        with transport(lambda request: httpx.Response(200, stream=stream)), CHECK.assertRaises(ValueError):
            await TOOL.generate_answer(MESSAGES, is_stream=False, config=CONFIG)
        CHECK.assertTrue(stream.closed)


async def check_stream_protocol():
    answer, outputs, calls = "标准答案内容" * 30 + " END", [], []
    multiline = json.dumps({"choices": [{"index": 0, "delta": {"content": answer[:35]},
                                        "finish_reason": None}]}, indent=2)
    stream = FakeStream([
        ": heartbeat\n\nevent: message\nid: 1\nretry: 1000\n" + chunk(role="assistant"),
        chunk(reasoning_content=PRIVATE), chunk(tool_calls=[{"arguments": PRIVATE}]),
        "\n".join("data: " + line for line in multiline.splitlines()) + "\n\n",
        chunk(answer[35:80]), chunk(answer[80:]), chunk(finish="stop"),
        data({"choices": [], "usage": {"total_tokens": 123}}), "data: [DONE]\n\n",
    ])

    async def handler(request):
        calls.append(json.loads(request.content))
        return sse(stream)

    async def emit(text):
        outputs.append(text)

    with transport(handler):
        result = await TOOL.generate_answer(MESSAGES, is_stream=True, emit_delta=emit, config=CONFIG)
    CHECK.assertEqual(result, answer)
    CHECK.assertEqual("".join(outputs), answer)
    CHECK.assertTrue(all(1 <= len(part) <= 64 for part in outputs))
    CHECK.assertTrue(calls[0]["stream"])
    CHECK.assertNotIn(PRIVATE, "".join(outputs))
    CHECK.assertTrue(stream.closed)
    # stop 已完整到达时，正常 EOF 不强求额外 DONE 事件。
    stream = FakeStream([chunk("normal EOF", "stop").rstrip("\n")])
    with transport(lambda request: sse(stream)):
        CHECK.assertEqual(await TOOL.generate_answer(MESSAGES, is_stream=True, config=CONFIG), "normal EOF")
    CHECK.assertTrue(stream.closed)


async def check_stream_invalid():
    sequences = (
        [chunk("partial")], [chunk("x", "length")], [chunk("x", "tool_calls")],
        [chunk(finish="stop"), "data: [DONE]\n\n"], ["data: [DONE]\n\n"],
        ["data: not json\n\n"], [data({"error": PRIVATE})], [data({"choices": []})],
        [data({"choices": [{"index": 1, "delta": {"content": "x"}}]})],
        [data({"choices": [{"delta": {"content": ["x"]}}]})],
        [data({"choices": [{"delta": {"refusal": PRIVATE}}]})],
        [chunk("x", "stop"), chunk("after stop")],
        [chunk("x", "stop"), chunk(finish="stop")],
        [chunk("<thi"), chunk("nk>secret"), chunk(finish="stop")],
        [chunk("x" * 129, "stop")], ["not SSE\n\n"],
    )
    for parts in sequences:
        stream, calls = FakeStream(parts), []

        async def handler(request):
            calls.append(request)
            return sse(stream)

        with transport(handler), CHECK.assertRaises(ValueError):
            await TOOL.generate_answer(MESSAGES, is_stream=True, config=replace(CONFIG, max_chars=128))
        CHECK.assertEqual(len(calls), 1)
        CHECK.assertTrue(stream.closed)
    stream = FakeStream([json.dumps(complete())])
    with transport(lambda request: httpx.Response(200, stream=stream)), CHECK.assertRaises(ValueError):
        await TOOL.generate_answer(MESSAGES, is_stream=True, config=CONFIG)
    CHECK.assertTrue(stream.closed)


async def check_delta_budget():
    outputs = []

    async def emit(text):
        outputs.append(text)

    buffer = TOOL._DeltaBuffer(emit)
    for index in range(12000):
        buffer.last_flush -= 1
        await buffer.append("字")
    await buffer.flush()
    CHECK.assertEqual("".join(outputs), "字" * 12000)
    CHECK.assertLessEqual(len(outputs), 375)
    CHECK.assertTrue(all(32 <= len(part) <= 64 for part in outputs))
    CHECK.assertTrue(buffer.delivered)
    outputs.clear()
    buffer = TOOL._DeltaBuffer(emit)
    await buffer.append("short")
    CHECK.assertEqual(outputs, [])
    await buffer.flush()
    CHECK.assertEqual(outputs, ["short"])


async def check_status_retries():
    for status in (408, 429, 500, 503):
        calls = []

        async def handler(request):
            calls.append(request)
            return httpx.Response(status) if len(calls) == 1 else httpx.Response(200, json=complete("ok"))

        with transport(handler):
            CHECK.assertEqual(await TOOL.generate_answer(MESSAGES, is_stream=False, config=CONFIG), "ok")
        CHECK.assertEqual(len(calls), 2)
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(503)

    with transport(handler), CHECK.assertRaises(httpx.HTTPStatusError):
        await TOOL.generate_answer(MESSAGES, is_stream=False, config=CONFIG)
    CHECK.assertEqual(len(calls), CONFIG.max_attempts)
    for status in (400, 401, 403, 404, 307):
        calls = []

        async def handler(request):
            calls.append(request)
            return httpx.Response(status, headers={"location": "https://example.invalid/unexpected"})

        with transport(handler), CHECK.assertRaises(httpx.HTTPStatusError):
            await TOOL.generate_answer(MESSAGES, is_stream=False, config=CONFIG)
        CHECK.assertEqual(len(calls), 1)


async def check_visibility_retry_boundary():
    for prefix, count in (("small", 2), ("visible" * 10, 1)):
        outputs, calls, streams = [], [], []

        async def emit(text):
            outputs.append(text)

        async def handler(request):
            calls.append(request)
            stream = (FakeStream([chunk(prefix)], error=httpx.ReadError(PRIVATE)) if len(calls) == 1
                      else FakeStream([chunk("retry answer", "stop"), "data: [DONE]\n\n"]))
            streams.append(stream)
            return sse(stream)

        with transport(handler):
            if count == 2:
                result = await TOOL.generate_answer(MESSAGES, is_stream=True, emit_delta=emit, config=CONFIG)
                CHECK.assertEqual(result, "retry answer")
                CHECK.assertEqual(outputs, ["retry answer"])
            else:
                with CHECK.assertRaises(httpx.ReadError):
                    await TOOL.generate_answer(MESSAGES, is_stream=True, emit_delta=emit, config=CONFIG)
                CHECK.assertEqual("".join(outputs), prefix[:64])
        CHECK.assertEqual(len(calls), count)
        CHECK.assertTrue(all(stream.closed for stream in streams))


async def check_callback_failure():
    calls, outputs = [], []
    stream = FakeStream([chunk("x" * 70), chunk(finish="stop")])

    async def handler(request):
        calls.append(request)
        return sse(stream)

    async def emit(text):
        outputs.append(text)
        raise httpx.ReadError(PRIVATE + " callback after writing")

    with transport(handler), CHECK.assertRaises(httpx.ReadError):
        await TOOL.generate_answer(MESSAGES, is_stream=True, emit_delta=emit, config=CONFIG)
    CHECK.assertEqual((len(calls), len(outputs)), (1, 1))
    CHECK.assertTrue(stream.closed)


def live_reporters():
    return [task for task in asyncio.all_tasks() if not task.done()
            and getattr(task.get_coro(), "__name__", "") == "_report_wait"]


async def check_cancel_timeout():
    for cancel in (True, False):
        stream = FakeStream(wait=True)
        with transport(lambda request: sse(stream)):
            task = asyncio.create_task(TOOL.generate_answer(
                MESSAGES, is_stream=True, config=replace(CONFIG, timeout=1)))
            await stream.entered.wait()
            if cancel:
                task.cancel()
                with CHECK.assertRaises(asyncio.CancelledError):
                    await task
            else:
                with CHECK.assertRaises(TimeoutError):
                    await task
        CHECK.assertTrue(stream.closed)
        CHECK.assertEqual(live_reporters(), [])


async def check_safe_logs_and_heartbeat():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
        with transport(lambda request: httpx.Response(200, json=complete(PRIVATE + "_answer"))):
            await TOOL.generate_answer(MESSAGES, is_stream=False, config=CONFIG)
        stream = FakeStream(error=httpx.ReadError(PRIVATE + " https://example.invalid/?signed=secret"))
        with transport(lambda request: sse(stream)), CHECK.assertRaises(httpx.ReadError):
            await TOOL.generate_answer(MESSAGES, is_stream=True, config=replace(CONFIG, max_attempts=1))
        with patch.object(TOOL.asyncio, "sleep", new=AsyncMock(side_effect=[None, asyncio.CancelledError])) as sleep:
            with CHECK.assertRaises(asyncio.CancelledError):
                await TOOL._report_wait(TOOL.time.monotonic())
            CHECK.assertEqual(sleep.await_args_list[0].args, (15,))
    text = "\n".join(logs.output)
    for forbidden in (PRIVATE, CONFIG.base_url, "signed=secret", "Authorization", "Bearer "):
        CHECK.assertNotIn(forbidden, text)
    for required in ("开始请求", "字符数=", "增量事件=", "等待答案服务", "异常类型=ReadError", "位置=", "已释放"):
        CHECK.assertIn(required, text)
    CHECK.assertEqual(live_reporters(), [])


def main():
    groups = (
        ("不可变配置、敏感字段隐藏、URL与数值边界", check_config),
        ("环境共享回退、专用覆盖、空白回退与安全异常", check_env),
        ("消息与流式参数预检、非法输入零请求", check_inputs),
        ("非流式真实HTTP契约、完整正文、回调禁用及输入不变", check_nonstream),
        ("非流式空值/截断/非法结构/长度/编码拒绝及资源关闭", check_nonstream_failures),
        ("SSE角色/多行/usage解析、思考工具过滤、stop与最终flush", check_stream_protocol),
        ("试用计时与用量请求隔离、异常后释放", check_meter),
        ("SSE缺stop/截断/非法JSON/候选/重复终止/长度边界", check_stream_invalid),
        ("32到64字符合并、12000字符事件预算与短尾部flush", check_delta_budget),
        ("可恢复状态有限重试、认证和重定向不重试", check_status_retries),
        ("首次可见输出前重试丢弃前缀、输出后禁止重试", check_visibility_retry_boundary),
        ("增量回调写入后报错禁止重试", check_callback_failure),
        ("取消和总超时透传、响应客户端与心跳清理", check_cancel_timeout),
        ("15秒进度和安全日志、不输出正文凭据或签名URL", check_safe_logs_and_heartbeat),
    )
    # Windows 创建事件循环需要本地 socketpair；先初始化，再封锁业务网络。
    with asyncio.Runner() as runner:
        runner.get_loop()
        with patch.object(TOOL, "load_answer_config", side_effect=AssertionError("Unexpected .env read")), \
             patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as connect, \
             patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw:
            for title, function in groups:
                # 环境读取专项自行替换 dotenv/环境，允许调用原始配置函数。
                if function is check_env:
                    with patch.object(TOOL, "load_answer_config", _LOAD_CONFIG):
                        function()
                elif inspect.iscoroutinefunction(function):
                    runner.run(function())
                else:
                    function()
                print("PASS:", title)
            connect.assert_not_called()
            raw.assert_not_called()
    print("PASS groups:", len(groups))


_LOAD_CONFIG = TOOL.load_answer_config


if __name__ == "__main__":
    main()
