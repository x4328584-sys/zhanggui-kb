"""图片链接刷新离线验证：真实 SDK 签名、节点、API 和历史公开边界。

只使用虚构凭据与固定时钟；阻断网络、dotenv 和 .env 文件读取。
"""

import asyncio
import builtins
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import importlib
import io
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from minio import Minio

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CHECK = TestCase()
PRIVATE = "PRIVATE_IMAGE_REFRESH_FIXTURE"
ACCESS = "fixture-refresh-access"
SECRET = "fixture-refresh-secret-DO-NOT-LOG"
OLD_SIGNATURE = "f" * 64
OLD_BASE = "http://129.211.164.73:9000/zhanggui-images"
CURRENT = "https://storage-current.example.invalid:9443"
BUCKET = "zhanggui-images"
OBJECT = "zhanggui-images/" + "a" * 24 + "/" + "b" * 32 + "/" + "c" * 64 + ".jpg"
OLD = (OLD_BASE + "/" + OBJECT + "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
       "&X-Amz-Credential=old-access%2F20261010%2Fus-east-1%2Fs3%2Faws4_request"
       "&X-Amz-Date=20261010T010203Z&X-Amz-Expires=604800"
       "&X-Amz-SignedHeaders=host&X-Amz-Signature=" + OLD_SIGNATURE
       + "&versionId=old-version&response-content-disposition=attachment")
EXTERNAL = "https://external.example.invalid/image.png?token=" + PRIVATE
FIXED_TIME = datetime(2026, 11, 10, 2, 3, 4, tzinfo=timezone.utc)
ENV = {
    "MINIO_ENDPOINT": CURRENT,
    "MINIO_BUCKET": BUCKET,
    "MINIO_IMAGE_PREFIX": "zhanggui-images",
    "MINIO_PUBLIC_BASE_URL": CURRENT + "/" + BUCKET,
    "MINIO_LEGACY_PUBLIC_BASE_URLS": OLD_BASE,
    "MINIO_ACCESS_KEY": ACCESS,
    "MINIO_SECRET_KEY": SECRET,
    "MINIO_REGION": "ap-southeast-1",
    "MINIO_URL_MODE": "presigned",
    "MINIO_URL_EXPIRY_DAYS": "2",
}


@contextmanager
def offline_guard():
    """连同被业务降级吞掉的网络/.env 访问尝试也判定为测试失败。"""
    denied_reads = []

    def guarded_open(original):
        def open_file(file, *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)):
                name = Path(os.fsdecode(file)).name.lower()
                if name == ".env" or name.startswith(".env."):
                    denied_reads.append(name)
                    raise AssertionError("Offline image tests must not read environment files")
            return original(file, *args, **kwargs)
        return open_file

    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(target, side_effect=AssertionError("Offline access denied")))
                   for target in ("socket.create_connection", "socket.socket.connect",
                                  "socket.socket.connect_ex", "minio.api.Minio._url_open",
                                  "dotenv.load_dotenv", "dotenv.main.load_dotenv")]
        stack.enter_context(patch("builtins.open", side_effect=guarded_open(builtins.open)))
        stack.enter_context(patch("io.open", side_effect=guarded_open(io.open)))
        yield
        for mock in blocked:
            mock.assert_not_called()
        CHECK.assertEqual(denied_reads, [])


def assert_signed(url, *, object_name=OBJECT, config=None):
    """独立重算 SigV4，验证输出绑定当前 endpoint、对象、凭据和有效期。"""
    config = config or LINKS.load_image_link_config(ENV)
    parts = urlsplit(url)
    endpoint = urlsplit(config.endpoint)
    CHECK.assertEqual((parts.scheme, parts.netloc), (endpoint.scheme, endpoint.netloc))
    CHECK.assertEqual(parts.path, "/" + config.bucket + "/" + object_name)
    values = parse_qs(parts.query, strict_parsing=True)
    CHECK.assertEqual(set(values), {"X-Amz-Algorithm", "X-Amz-Credential", "X-Amz-Date",
                                   "X-Amz-Expires", "X-Amz-SignedHeaders", "X-Amz-Signature"})
    CHECK.assertTrue(all(len(value) == 1 for value in values.values()))
    scope = "20261110/" + config.region + "/s3/aws4_request"
    CHECK.assertEqual(values["X-Amz-Credential"], [config.access_key + "/" + scope])
    CHECK.assertEqual(values["X-Amz-Date"], ["20261110T020304Z"])
    CHECK.assertEqual(values["X-Amz-Expires"], [str(config.expiry_days * 86400)])
    CHECK.assertEqual(values["X-Amz-Algorithm"], ["AWS4-HMAC-SHA256"])
    CHECK.assertEqual(values["X-Amz-SignedHeaders"], ["host"])
    canonical_query = "&".join(sorted(item for item in parts.query.split("&")
                                       if not item.startswith("X-Amz-Signature=")))
    canonical = "\n".join(("GET", parts.path, canonical_query,
                            "host:" + parts.netloc + "\n", "host", "UNSIGNED-PAYLOAD"))
    to_sign = "\n".join(("AWS4-HMAC-SHA256", "20261110T020304Z", scope,
                          hashlib.sha256(canonical.encode()).hexdigest()))
    key = ("AWS4" + config.secret_key).encode()
    for value in ("20261110", config.region, "s3", "aws4_request"):
        key = hmac.new(key, value.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    CHECK.assertEqual(values["X-Amz-Signature"], [expected])
    CHECK.assertNotIn(OLD_SIGNATURE, url)
    CHECK.assertNotIn(config.secret_key, url)


def check_real_sdk_refresh():
    config = LINKS.load_image_link_config(ENV)
    CHECK.assertIsInstance(LINKS._signing_client(config), Minio)
    CHECK.assertNotIn(ACCESS, repr(config))
    CHECK.assertNotIn(SECRET, repr(config))
    source = [OLD, EXTERNAL, "/images/local.png", OLD,
              CURRENT + "/" + BUCKET + "/" + OBJECT]
    before = deepcopy(source)
    refreshed = LINKS.refresh_minio_image_urls(source, config=config)
    CHECK.assertEqual(source, before)
    CHECK.assertIsNot(refreshed, source)
    CHECK.assertEqual(len(refreshed), 3)
    assert_signed(refreshed[0], config=config)
    CHECK.assertEqual(refreshed[1:], [EXTERNAL, "/images/local.png"])
    CHECK.assertEqual(LINKS.minio_image_object_name(OLD, config), OBJECT)
    for extension in ("jpg", "png", "webp", "gif"):
        name = OBJECT[:-3] + extension
        assert_signed(LINKS.refresh_minio_image_urls([OLD_BASE + "/" + name], config=config)[0],
                      object_name=name, config=config)


def check_trust_and_path_boundaries():
    config = LINKS.load_image_link_config(ENV)
    bare = OLD_BASE + "/" + OBJECT
    malicious = [
        "http://129.211.164.73.evil.invalid:9000/" + BUCKET + "/" + OBJECT,
        "http://129.211.164.73:9001/" + BUCKET + "/" + OBJECT,
        "https://129.211.164.73:9000/" + BUCKET + "/" + OBJECT,
        bare.replace("/zhanggui-images/", "/zhanggui-images-private/", 1),
        "http://user:pass@129.211.164.73:9000/" + BUCKET + "/" + OBJECT,
        bare + "#fragment", bare + "\n", bare + " ", bare.replace("/", "\\", 1),
        OLD_BASE + "/zhanggui-images/pdf_files/private.pdf",
        OLD_BASE + "/../" + OBJECT,
        OLD_BASE + "/" + OBJECT.replace("/", "/../", 1),
        OLD_BASE + "/" + OBJECT.replace("/", "%2F", 1),
        OLD_BASE + "/" + OBJECT.replace("a", "%61", 1),
        OLD_BASE + "/" + OBJECT.replace("/", "/%252e%252e/", 1),
        bare.replace(".jpg", ".svg"), bare.replace(".jpg", ".pdf"),
        bare.replace("a" * 24, "a" * 23), bare.replace("b" * 32, "b" * 31),
        bare.replace("c" * 64, "c" * 63),
        "http://169.254.169.254/latest/meta-data/image.jpg", EXTERNAL,
        "file:///tmp/image.jpg", "//129.211.164.73:9000/" + OBJECT,
    ]
    for value in malicious:
        CHECK.assertIsNone(LINKS.minio_image_object_name(value, config))
    with patch.object(LINKS, "_signing_client") as signer:
        CHECK.assertEqual(LINKS.refresh_minio_image_urls(malicious, config=config), malicious)
        signer.assert_not_called()
    no_legacy = LINKS.load_image_link_config({**ENV, "MINIO_LEGACY_PUBLIC_BASE_URLS": ""})
    CHECK.assertIsNone(LINKS.minio_image_object_name(OLD, no_legacy))
    CHECK.assertEqual(LINKS.refresh_minio_image_urls([OLD], config=no_legacy), [OLD])


def check_configuration_and_fallback():
    original = [OLD, EXTERNAL]
    CHECK.assertIsNone(LINKS.load_image_link_config({}))
    with patch.dict(os.environ, {}, clear=True):
        result = LINKS.refresh_minio_image_urls(original)
        CHECK.assertEqual(result, original)
        CHECK.assertIsNot(result, original)
    cases = (
        {"MINIO_ENDPOINT": "https://user:pass@invalid.example"},
        {"MINIO_ENDPOINT": CURRENT + "/bucket"},
        {"MINIO_BUCKET": "bad/bucket"}, {"MINIO_IMAGE_PREFIX": "../private"},
        {"MINIO_PUBLIC_BASE_URL": CURRENT + "/bucket?token=" + PRIVATE},
        {"MINIO_LEGACY_PUBLIC_BASE_URLS": "file:///tmp"},
        {"MINIO_ACCESS_KEY": ""}, {"MINIO_SECRET_KEY": ""},
        {"MINIO_REGION": ""}, {"MINIO_REGION": "invalid/region"},
        {"MINIO_URL_EXPIRY_DAYS": "0"}, {"MINIO_URL_EXPIRY_DAYS": "8"},
        {"MINIO_URL_EXPIRY_DAYS": "invalid"}, {"MINIO_URL_MODE": "invalid"},
    )
    for updates in cases:
        with CHECK.assertRaises(ValueError):
            LINKS.load_image_link_config({**ENV, **updates})
        with patch.dict(os.environ, {**ENV, **updates}, clear=True):
            CHECK.assertEqual(LINKS.refresh_minio_image_urls(original), original)
    for days in (1, 7):
        config = LINKS.load_image_link_config({**ENV, "MINIO_URL_EXPIRY_DAYS": str(days)})
        assert_signed(LINKS.refresh_minio_image_urls([OLD], config=config)[0], config=config)
    with patch.object(Minio, "presigned_get_object", side_effect=RuntimeError(SECRET + OLD + PRIVATE)):
        CHECK.assertEqual(LINKS.refresh_minio_image_urls(original), original)
    CHECK.assertEqual(LINKS.refresh_minio_image_urls([]), [])
    for invalid in (None, "url", [None], [{"url": OLD}]):
        with CHECK.assertRaises(ValueError):
            LINKS.refresh_minio_image_urls(invalid)
    CHECK.assertEqual(original, [OLD, EXTERNAL])


def check_public_mode():
    config = LINKS.load_image_link_config({**ENV, "MINIO_URL_MODE": "public",
                                          "MINIO_ACCESS_KEY": "", "MINIO_SECRET_KEY": "",
                                          "MINIO_PUBLIC_BASE_URL": "https://cdn.example.invalid/images"})
    with patch.object(LINKS, "_signing_client") as signer:
        result = LINKS.refresh_minio_image_urls([OLD, EXTERNAL], config=config)
        CHECK.assertEqual(result, [config.public_base + "/" + OBJECT, EXTERNAL])
        signer.assert_not_called()


async def check_node_before_save_and_final():
    for precomputed, defer in ((True, False), (False, False), (False, True)):
        initial = {"session_id": "image-node", "task_id": "image-turn", "is_stream": False,
                   "original_query": PRIVATE + " question", "item_names": ["fixture"],
                   "reranked_docs": [{"text": "![fixture](" + OLD + ")", "title": "fixture",
                                      "source_type": "milvus", "pk": 1}]}
        if precomputed:
            initial.update(answer=PRIVATE + " answer", image_urls=[OLD, EXTERNAL])
        before, actions, saved, events = deepcopy(initial), [], [], []

        async def save(*args, **kwargs):
            saved.append(deepcopy(kwargs["image_urls"]))
            actions.append("saved")

        async def emit(event, data):
            actions.append(event)
            events.append(deepcopy(data))

        runtime = SimpleNamespace(context=SimpleNamespace(
            emit=emit, history_store=object(), defer_answer_persistence=defer))
        with patch.object(NODE, "save_chat_message", side_effect=save) as persist, \
             patch.object(NODE, "generate_answer", new=AsyncMock(return_value=PRIVATE + " answer")) as model:
            result = await NODE.node_answer_output(initial, runtime)
        CHECK.assertEqual(initial, before)
        assert_signed(result["image_urls"][0])
        if precomputed:
            model.assert_not_awaited()
            CHECK.assertEqual(result["image_urls"][1], EXTERNAL)
        else:
            model.assert_awaited_once()
        if defer:
            persist.assert_not_awaited()
            CHECK.assertEqual(actions, [])
        else:
            CHECK.assertEqual(actions, ["saved", "final"])
            CHECK.assertEqual(saved[0], result["image_urls"])
            CHECK.assertEqual(events[0]["images"], result["image_urls"])
            CHECK.assertEqual(events[0]["image_urls"], result["image_urls"])


async def check_service_final_history_and_capacity():
    rows = [{"role": "assistant", "text": PRIVATE, "images": [{"url": OLD}, {"url": EXTERNAL}]},
            {"role": "assistant", "text": "second", "image_urls": [OLD], "images": [EXTERNAL]},
            {"role": "user", "text": "question"}]
    before = deepcopy(rows)
    database = SimpleNamespace(configured=True, load_history=AsyncMock(return_value=rows),
                               append_user=AsyncMock(), complete_turn=AsyncMock(), close=AsyncMock())
    source = {"status": "completed", "answer": PRIVATE, "images": [{"url": OLD}, EXTERNAL],
              "citations": [], "_history": {"item_names": [], "rewritten_query": "fixture"}}
    source_before = deepcopy(source)

    async def runner(state, emit, *, stream):
        return source

    service = API.QueryService(runner, history_store=database, execution_mode="stub")
    try:
        history = await service.get_history("image-session")
        CHECK.assertEqual(rows, before)
        CHECK.assertEqual(history["items"], history["history"])
        CHECK.assertIsNot(history["items"], history["history"])
        CHECK.assertNotIn("images", history["items"][2])
        for row in history["items"][:2]:
            assert_signed(row["image_urls"][0])
            CHECK.assertEqual(row["images"], row["image_urls"])
            CHECK.assertIsNot(row["images"], row["image_urls"])
        CHECK.assertEqual(history["items"][0]["image_urls"][1], EXTERNAL)
        CHECK.assertEqual(len(history["items"][1]["image_urls"]), 1)
        database.complete_turn.assert_not_awaited()
        database.append_user.assert_not_awaited()
        history["items"][0]["images"].append("changed")
        CHECK.assertNotEqual(history["items"], history["history"])
        CHECK.assertEqual(rows, before)

        accepted = await service.submit(API.QueryRequest(query="fixture", session_id="image-session"))
        final = await service.wait_result(accepted["session_id"], accepted["query_id"])
        CHECK.assertEqual(final["status"], "completed")
        CHECK.assertEqual(source, source_before)
        CHECK.assertEqual(rows, before)
        assert_signed(final["image_urls"][0])
        CHECK.assertEqual(final["images"], final["image_urls"])
        saved = database.complete_turn.await_args.args[3]
        CHECK.assertEqual(saved["image_urls"], final["image_urls"])
        query = service._sessions[accepted["session_id"]].queries[accepted["query_id"]]
        frames = [frame for _, frame in query.events if "event: final\n" in frame]
        CHECK.assertEqual(len(frames), 1)
        payload = json.loads(next(line[6:] for line in frames[0].splitlines() if line.startswith("data: ")))
        CHECK.assertEqual(payload["image_urls"], final["image_urls"])

        # 图片签名变长后必须重新计入终态容量，不能让未检查的刷新结果进入 SSE。
        with patch.object(API, "refresh_minio_image_urls", return_value=["https://example.invalid/" + "a" * 70000]):
            limited = service._prepare_final("image-capacity", API._Query("turn-capacity", False), source)
        CHECK.assertEqual(limited["error_code"], "EVENT_BUFFER_LIMIT")
        CHECK.assertEqual(source, source_before)
    finally:
        await service.close()


async def main():
    global LINKS, NODE, API
    with patch.dict(os.environ, ENV, clear=True), offline_guard(), \
         patch("minio.api.time.utcnow", return_value=FIXED_TIME), \
         CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
        LINKS = importlib.import_module("utils.image_url_utils")
        NODE = importlib.import_module("app.query_process.agent.nodes.node_answer_output")
        API = importlib.import_module("app.query_process.api.query_service")
        LINKS._signing_client.cache_clear()
        groups = [("真实SDK签名、当前地址与对象键、独立HMAC验证、输入不变", check_real_sdk_refresh),
                  ("严格地址/桶/图片路径边界、恶意编码拒绝、外部链接不访问", check_trust_and_path_boundaries),
                  ("配置缺失/错误、签名异常降级与有效期边界", check_configuration_and_fallback),
                  ("公开地址模式不创建签名器", check_public_mode)]
        for label, function in groups:
            function()
            print("PASS:", label)
        await check_node_before_save_and_final()
        print("PASS: 答案节点前置/生成/延迟存档三分支、保存与final一致")
        await check_service_final_history_and_capacity()
        print("PASS: API终态与SSE刷新、历史兼容复制、容量预检")
        LINKS._signing_client.cache_clear()
    output = "\n".join(logs.output)
    for forbidden in (PRIVATE, ACCESS, SECRET, OLD, OLD_SIGNATURE, "X-Amz-Signature", OBJECT):
        CHECK.assertNotIn(forbidden, output)
    for expected in ("开始", "完成", "耗时=", "更新数=", "失败数=", "输出数=", "异常类型=", "位置="):
        CHECK.assertIn(expected, output)
    print("PASS: 日志含阶段/数量/耗时/异常位置且无正文、凭据、完整签名链接")
    print("PASS groups: 7; network calls: 0; .env reads: 0")


if __name__ == "__main__":
    asyncio.run(main())
