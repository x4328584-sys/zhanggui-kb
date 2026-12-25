"""真实 MCP SDK + 内存 HTTP 传输验证；禁止请求百炼或其他外网。"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
from kb import web_search_mcp as client

CHECK = TestCase()
CONFIG = client.WebSearchConfig(api_key="PRIVATE_TEST_KEY", timeout=3, max_attempts=2)
REAL_CLIENT = httpx.AsyncClient


class Server:
    def __init__(self, mode="sse", status=200):
        self.mode, self.status = mode, status
        self.methods, self.calls, self.deleted, self.auth = [], 0, 0, []
        self.entered = asyncio.Event()

    async def handle(self, request):
        self.auth.append(request.headers.get("Authorization"))
        if request.method == "DELETE":
            self.deleted += 1
            return httpx.Response(200)
        if request.method == "GET":
            return httpx.Response(405)
        body = json.loads(request.content)
        method = body["method"]
        self.methods.append(method)
        if method.startswith("notifications/"):
            return httpx.Response(202)
        if method == "initialize":
            if self.status != 200:
                return httpx.Response(self.status, json={"error": "PRIVATE_ERROR"})
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fake-search", "version": "1"}}
            return httpx.Response(200, headers={"Mcp-Session-Id": "PRIVATE_SESSION"},
                                  json={"jsonrpc": "2.0", "id": body["id"], "result": result})
        if method == "tools/list":
            result = {"tools": [{"name": "search_pro", "inputSchema": {"type": "object",
                       "properties": {"query": {"type": "string", "minLength": 2, "maxLength": 500}},
                       "required": ["query"], "additionalProperties": False}}]}
        elif method == "tools/call":
            self.calls += 1
            self.entered.set()
            CHECK.assertEqual(body["params"]["name"], "search_pro")
            CHECK.assertEqual(body["params"]["arguments"], {"query": "PRIVATE_QUERY"})
            if self.mode == "wait":
                await asyncio.Event().wait()
            result = {"isError": False, "content": [{"type": "text", "text": json.dumps({
                "status": 200, "pages": [{"title": "PRIVATE_TITLE", "snippet": "PRIVATE_SNIPPET",
                                          "url": "https://example.com/a"}]})}]}
        else:
            raise AssertionError("Unexpected MCP method")
        packet = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if self.mode == "sse" and method == "tools/call":
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text="event: message\ndata: " + json.dumps(packet) + "\n\n")
        return httpx.Response(200, json=packet)


@asynccontextmanager
async def fixture(server):
    clients = []

    def factory(*args, **kwargs):
        CHECK.assertFalse(kwargs["follow_redirects"])
        http = REAL_CLIENT(*args, **kwargs, transport=httpx.MockTransport(server.handle))
        clients.append(http)
        return http

    with patch.object(client.httpx, "AsyncClient", side_effect=factory):
        yield
    CHECK.assertTrue(clients and all(http.is_closed for http in clients))


async def main():
    for mode in ("json", "sse"):
        server = Server(mode)
        with CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
            async with fixture(server):
                result = await client.search_web_mcp("PRIVATE_QUERY", CONFIG)
        CHECK.assertEqual(len(result), 1)
        CHECK.assertEqual(server.calls, 1)
        CHECK.assertEqual(server.deleted, 1)
        CHECK.assertIn("tools/list", server.methods)
        CHECK.assertTrue(all(auth == "Bearer PRIVATE_TEST_KEY" for auth in server.auth))
        CHECK.assertNotIn("PRIVATE_", "\n".join(logs.output))
    print("PASS: real SDK JSON/SSE parsing, auth, tool schema, DELETE and client closure, safe logs")

    for status, attempts in ((401, 1), (403, 1), (429, 2), (500, 2)):
        server = Server(status=status)
        async with fixture(server):
            with CHECK.assertRaises(Exception):
                await client.search_web_mcp("PRIVATE_QUERY", CONFIG)
        CHECK.assertEqual(server.methods.count("initialize"), attempts)
    print("PASS: auth failures are not retried; transient HTTP failures are bounded")

    server = Server("wait")
    async with fixture(server):
        task = asyncio.create_task(client.search_web_mcp("PRIVATE_QUERY", CONFIG))
        await asyncio.wait_for(server.entered.wait(), 2)
        task.cancel()
        with CHECK.assertRaises(asyncio.CancelledError):
            await task
    CHECK.assertEqual(server.deleted, 1)
    CHECK.assertFalse(client._active_mcp.get())
    CHECK.assertFalse(any(t.get_coro().__name__ == "_report_wait" for t in asyncio.all_tasks()))
    print("PASS: external cancellation closes SDK session and heartbeat without swallowing cancellation")

    server = Server("wait")
    async with fixture(server):
        with CHECK.assertRaises(TimeoutError):
            await client.search_web_mcp("PRIVATE_QUERY", replace(CONFIG, timeout=1))
    CHECK.assertEqual(server.deleted, 1)
    CHECK.assertEqual(server.calls, 1)
    CHECK.assertFalse(client._active_mcp.get())
    print("PASS: total deadline releases MCP session and HTTP client")
    print("PASS groups: 4")


if __name__ == "__main__":
    asyncio.run(main())
