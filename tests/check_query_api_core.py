"""迁移后的查询API核心：真实FastAPI组装、默认runner派发及旧路径兼容。"""
import asyncio
from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
import json
import logging
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from app.query_process.api import query_service as core
from kb.web import query_service as legacy
from kb.web.file_import_service import WebConfig, create_app
from kb.web.query_runner import NODE_LABELS, BASE_NODES
from check_query_history import MemoryHistoryStore, finish_thread, threaded
from check_query_web_service import UnconfiguredHistoryStore, assert_stream, check, collect, completed


def build_app(root, name, history_store):
    """使用真实create_app注入存储；不替换QueryService或默认runner。"""
    return create_app(config=WebConfig(output_dir=root / name), query_history_store=history_store,
                      graph_runner=lambda *args: {}, archiver=lambda *args: None, query_execution_mode='stub')


def run_checks():
    passed = []
    with TemporaryDirectory() as directory, ExitStack() as cleanup:
        cleanup.callback(logging.shutdown)
        root = Path(directory)
        network = cleanup.enter_context(patch('socket.create_connection', side_effect=AssertionError('network forbidden')))
        requests = cleanup.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden')))

        for name in ('QueryRequest', 'QueryService', 'router', 'post_query', 'stream_query',
                     'get_query_page', 'get_query_history', 'delete_query_history', 'query_health'):
            check.assertIs(getattr(core, name), getattr(legacy, name))
        for first, second in [('app.query_process.api.query_service', 'kb.web.query_service'),
                              ('kb.web.query_service', 'app.query_process.api.query_service')]:
            script = ('import importlib, socket\n'
                      'def forbidden(*args, **kwargs): raise AssertionError("network forbidden")\n'
                      'socket.create_connection = forbidden\n'
                      f'a = importlib.import_module({first!r})\n'
                      f'b = importlib.import_module({second!r})\n'
                      'assert a.QueryService is b.QueryService and a.router is b.router\n')
            fresh = subprocess.run([sys.executable, '-X', 'utf8', '-c', script],
                                   cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                   text=True, encoding='utf-8', timeout=15)
            check.assertEqual(fresh.returncode, 0, fresh.stderr[-1000:])
        check.assertEqual(core.QueryService.__module__, core.__name__)
        check.assertEqual(core.post_query.__module__, core.__name__)
        check.assertEqual(core.run_query_graph.__module__, core.__name__)
        app = build_app(root, 'routes', UnconfiguredHistoryStore())
        check.assertIs(type(app.state.query_service), core.QueryService)
        # 当前FastAPI延迟展开include_router；也兼容直接展开路由的版本。
        registered = [nested for route in app.routes
                      for nested in (route.original_router.routes if hasattr(route, 'original_router') else [route])]
        routes = Counter((route.path, method) for route in registered
                         for method in getattr(route, 'methods', []))
        expected = [('/query', 'POST'), ('/stream/{session_id}', 'GET'),
                    ('/history/{session_id}', 'GET'), ('/history/{session_id}', 'DELETE'),
                    ('/query.html', 'GET'), ('/chat.html', 'GET'), ('/health', 'GET')]
        for route in expected:
            check.assertEqual(routes[route], 1, '查询API不能在迁移后重复注册')
        with TestClient(app) as client:
            old_page, new_page = client.get('/query.html'), client.get('/chat.html')
            check.assertEqual((old_page.status_code, new_page.status_code), (200, 200))
            check.assertEqual(old_page.text, new_page.text)
            check.assertIn('text/html', old_page.headers['content-type'])
            check.assertIn('EventSource', new_page.text)
            check.assertEqual(client.get('/import.html').status_code, 200)
        passed.append('新API承载真实类与路由、旧模块同对象兼容、真实应用单注册及两页面路径可读')

        async def verify_core_adapter():
            events = []
            async def emit(name, data):
                events.append((name, data))
            state = {'session_id': 'adapter_session', 'task_id': 'adapter_task',
                     'original_question': 'PRIVATE_API_主图问题', 'chat_history': [],
                     'query_execution_mode': 'stub'}
            before = deepcopy(state)
            result = await core.run_query_graph(state, emit, history_store=UnconfiguredHistoryStore())
            check.assertEqual(state, before)
            check.assertEqual(result['status'], 'stub')
            check.assertEqual({data['node'] for name, data in events if name == 'progress'}, BASE_NODES)
            check.assertFalse(any(name == 'delta' for name, _ in events))
            check.assertEqual(result['done_list'], [name for name in NODE_LABELS if name in BASE_NODES])
        asyncio.run(verify_core_adapter())
        passed.append('新核心runner实际转发至八节点主图，默认非流式、不修改输入状态且无真实业务外连')

        store, captured = MemoryHistoryStore(), []
        session = 'api_core_history'
        store.backing[session] = [MemoryHistoryStore._message(session, 'previous', role, text)
                                  for role, text in [('user', 'PRIVATE_API_之前问题'), ('assistant', 'PRIVATE_API_之前回答')]]
        async def recording_runner(state, emit, *, stream=False, history_store=None):
            captured.append((deepcopy(state), stream, history_store))
            await emit('progress', {'node': 'api_fixture', 'label': '核心派发', 'status': 'done',
                                   'completed': 1, 'total': 1, 'percent': 100})
            await emit('delta', {'text': 'PRIVATE_API_增量'})
            return completed('PRIVATE_API_默认完整回答')
        with patch.object(core, 'run_query_graph', new=recording_runner):
            app = build_app(root, 'default-dispatch', store)
            with TestClient(app) as client:
                response = client.post('/query', json={'query': 'PRIVATE_API_本轮问题', 'session_id': session})
                check.assertEqual(response.status_code, 200)
                final = response.json()
                check.assertEqual(final['answer'], 'PRIVATE_API_默认完整回答')
                check.assertTrue(final['history_persisted'])
                check.assertEqual(len(captured), 1)
                state, stream, injected = captured[0]
                check.assertIs(injected, store)
                check.assertFalse(stream)
                check.assertEqual(state['session_id'], session)
                check.assertEqual(state['task_id'], final['query_id'])
                check.assertEqual(state['original_question'], 'PRIVATE_API_本轮问题')
                check.assertEqual(state['chat_history'], [
                    {'role': 'user', 'content': 'PRIVATE_API_之前问题'},
                    {'role': 'assistant', 'content': 'PRIVATE_API_之前回答'}])
                events = collect(client, final)
                check.assertEqual(assert_stream(events, final), final)
                check.assertFalse(any(event['event'] == 'delta' for event in events))
        passed.append('真实/query默认派发到新API.run_query_graph，注入同一存储和查询/轮次/会话/历史，默认200')

        entered, release = Event(), Event()
        async def gated_runner(state, emit, *, stream=False, history_store=None):
            check.assertTrue(stream)
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.005)
            await emit('delta', {'text': '流式答案'})
            return completed('流式答案')
        with patch.object(core, 'run_query_graph', new=gated_runner):
            app = build_app(root, 'stream-dispatch', UnconfiguredHistoryStore())
            with TestClient(app) as client:
                posting = threaded(lambda: client.post('/query', json={'query': '等待问题', 'is_stream': True}))
                try:
                    check.assertTrue(entered.wait(3))
                    check.assertTrue(posting[1].wait(1), '流式POST等待了runner，未立即返回')
                    response = finish_thread(posting)
                    check.assertEqual(response.status_code, 202)
                    check.assertFalse(release.is_set())
                    accepted = response.json()
                finally:
                    release.set()
                events = collect(client, accepted)
                final = assert_stream(events, accepted)
                check.assertEqual(final['answer'], '流式答案')
                check.assertEqual(''.join(event['data']['text'] for event in events if event['event'] == 'delta'), final['answer'])
        passed.append('显式流式提交在新runner等待时已返回202，随后SSE交付增量与唯一完整终态')

        cancelled = Event()
        async def broken_runner(state, emit, *, stream=False, history_store=None):
            raise RuntimeError('PRIVATE_API_EXCEPTION_TOKEN')
        async def slow_runner(state, emit, *, stream=False, history_store=None):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        for name, runner, expected_code, http_code in [
            ('failed', broken_runner, 'QUERY_FAILED', 500),
            ('timeout', slow_runner, 'QUERY_TIMEOUT', 504),
        ]:
            with patch.object(core, 'run_query_graph', new=runner):
                app = build_app(root, name, UnconfiguredHistoryStore())
                app.state.query_service.timeout_seconds = 0.05
                with TestClient(app) as client:
                    for streaming in (False, True):
                        cancelled.clear()
                        response = client.post('/query', json={'query': '失败场景', 'is_stream': streaming})
                        check.assertEqual(response.status_code, 202 if streaming else http_code)
                        received = response.json()
                        events = collect(client, received)
                        final = assert_stream(events, received)
                        check.assertEqual(final['status'], 'failed')
                        check.assertEqual(final['error_code'], expected_code)
                        check.assertEqual(sum(event['event'] == 'error' for event in events), 1)
                        check.assertNotIn('PRIVATE_API_EXCEPTION_TOKEN', json.dumps(events))
                        if not streaming:
                            check.assertEqual(final, received)
                        if name == 'timeout':
                            check.assertTrue(cancelled.is_set())
        passed.append('新API默认执行异常与超时的HTTP500/504、流式202、唯一error/final及超时回收保持一致')

        logs = '\n'.join(path.read_text(encoding='utf-8') for path in root.rglob('*.log'))
        check.assertNotIn('PRIVATE_API_', logs)
        network.assert_not_called()
        requests.assert_not_called()
        passed.append('迁移后日志无正文/异常凭据，存储与所有业务外连均被测试替身隔离')
    for message in passed:
        print('PASS:', message)
    print('PASS groups:', len(passed))


if __name__ == '__main__':
    run_checks()
