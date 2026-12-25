"""使用本机 TCP 验证 SSE 首段先于任务结束送达；runner 为测试替身。"""

import asyncio
import json
import logging
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
from unittest import TestCase

import httpx
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.web.file_import_service import create_app, WebConfig
from kb.web.query_history import MongoHistoryStore


def run_checks():
    check = TestCase()
    release, finished = Event(), Event()

    async def runner(state, emit, *, stream):
        await emit("progress", {"node": "fixture", "label": "传输验证", "status": "running",
                                "completed": 0, "total": 1, "percent": 0})
        await emit("delta", {"text": "第一段"})
        # 只有客户端已读到第一段并放行，才能产生第二段和最终事件。
        while not release.is_set():
            await asyncio.sleep(0.01)
        await emit("delta", {"text": "第二段"})
        finished.set()
        return {"status": "completed", "answer": "第一段第二段", "citations": [], "images": []}

    with TemporaryDirectory() as temporary:
        app = create_app(config=WebConfig(output_dir=Path(temporary)), query_runner=runner,
                         query_history_store=MongoHistoryStore(uri=""), query_execution_mode='stub')
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", log_level="error", access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started and worker.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            check.assertTrue(server.started)
            with httpx.Client(base_url=address, timeout=5, trust_env=False) as client:
                response = client.post("/query", json={"question": "本机传输测试", "stream": True})
                check.assertEqual(response.status_code, 202)
                task = response.json()
                event, texts, finals = "", [], []
                url = f"/stream/{task['session_id']}?query_id={task['query_id']}"
                with client.stream("GET", url) as stream:
                    check.assertEqual(stream.status_code, 200)
                    check.assertTrue(stream.headers["content-type"].startswith("text/event-stream"))
                    for line in stream.iter_lines():
                        if line.startswith("event: "):
                            event = line[7:]
                        elif line.startswith("data: "):
                            data = json.loads(line[6:])
                            if event == "delta":
                                texts.append(data["text"])
                                if len(texts) == 1:
                                    check.assertFalse(finished.is_set())
                                    release.set()
                            elif event == "final":
                                finals.append(data)
                check.assertEqual(texts, ["第一段", "第二段"])
                check.assertEqual(len(finals), 1)
                check.assertEqual(finals[0]["answer"], "第一段第二段")
                check.assertTrue(finished.is_set())
        finally:
            release.set()
            server.should_exit = True
            worker.join(8)
            listener.close()
            logging.shutdown()
        check.assertFalse(worker.is_alive())
    print("PASS: 本机TCP首段增量先于任务结束到达、最终完整答案唯一、服务与连接正常回收")
    print("PASS groups: 1")


if __name__ == "__main__":
    run_checks()
