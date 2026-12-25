"""检索 Web 的真实 HTTP / SSE 契约验证；默认主图只执行现有占位节点。"""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
import json
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import HTTPException
from fastapi.testclient import TestClient
from kb.web.file_import_service import WebConfig, create_app
from kb.web.query_service import QueryRequest, QueryService
from kb.web.query_runner import NODE_LABELS, BASE_NODES


check = TestCase()


class UnconfiguredHistoryStore:
    """显式隔离本机 .env，模拟尚未配置 MongoDB 的骨架服务。"""
    configured = False

    async def close(self):
        pass


def parse_sse(response):
    """解析真正 HTTP 返回的 SSE 帧，保留事件 ID 以验证回放边界。"""
    check.assertEqual(response.status_code, 200, response.text[:200])
    check.assertTrue(response.headers['content-type'].startswith('text/event-stream'))
    frames = []
    for block in response.text.replace('\r\n', '\n').split('\n\n'):
        fields, data = {}, []
        for line in block.splitlines():
            if not line or line.startswith(':'):
                continue
            key, separator, value = line.partition(':')
            if separator:
                value = value.removeprefix(' ')
                if key == 'data':
                    data.append(value)
                else:
                    fields[key] = value
        if data:
            fields['data'] = json.loads('\n'.join(data))
            frames.append(fields)
    return frames


def assert_stream(frames, accepted, *, expect_final=True):
    """检查握手、任务隔离、唯一终结和递增游标，不假设业务结果内容。"""
    check.assertTrue(frames)
    check.assertEqual(frames[0]['event'], 'ready')
    check.assertNotIn('id', frames[0])
    for frame in frames:
        check.assertEqual(frame['data']['session_id'], accepted['session_id'])
        check.assertEqual(frame['data']['query_id'], accepted['query_id'])
    ids = [frame['id'] for frame in frames[1:]]
    check.assertEqual(len(ids), len(set(ids)))
    check.assertTrue(all(value.startswith(accepted['query_id'] + ':') for value in ids))
    numbers = [int(value.rsplit(':', 1)[1]) for value in ids]
    check.assertEqual(numbers, sorted(numbers))
    finals = [frame for frame in frames if frame['event'] == 'final']
    check.assertEqual(len(finals), int(expect_final))
    if expect_final:
        check.assertEqual(frames[-1]['event'], 'final')
        for field, kind in [('answer', str), ('citations', list), ('images', list)]:
            check.assertIsInstance(finals[0]['data'][field], kind)
    return finals[0]['data'] if finals else None


def submit(client, question='PRIVATE_QUERY_TEST_问题', *, session_id=None, stream=True):
    body = {'question': question, 'stream': stream}
    if session_id is not None:
        body['session_id'] = session_id
    response = client.post('/query', json=body)
    check.assertEqual(response.status_code, 202 if stream else 200, response.text[:200])
    accepted = response.json()
    if stream:
        check.assertEqual(accepted['status'], 'accepted')
        check.assertEqual(accepted.get('stream', accepted.get('is_stream')), stream)
    else:
        check.assertIsInstance(accepted['answer'], str)
        check.assertIsInstance(accepted['done_list'], list)
        check.assertIsInstance(accepted['message'], str)
    check.assertEqual(accepted['mode'], 'stub')
    check.assertEqual(str(UUID(accepted['query_id'])), accepted['query_id'])
    if session_id is None:
        check.assertEqual(str(UUID(accepted['session_id'])), accepted['session_id'])
    else:
        check.assertEqual(accepted['session_id'], session_id)
    return accepted


def collect(client, accepted, *, headers=None, query_id=True):
    params = {'query_id': accepted['query_id']} if query_id else None
    response = client.get('/stream/' + accepted['session_id'], params=params, headers=headers)
    return parse_sse(response)


def make_app(root, name, runner=None, *, history_store=None, **options):
    app = create_app(config=WebConfig(output_dir=root / name), query_runner=runner,
                     graph_runner=lambda *args: {}, archiver=lambda *args: None, query_execution_mode='stub')
    app.state.query_service = QueryService(runner=runner,
        history_store=history_store if history_store is not None else UnconfiguredHistoryStore(),
        execution_mode='stub', **options)
    return app


def completed(answer):
    return {'answer': answer, 'citations': [], 'images': [], 'status': 'completed', 'mode': 'stub'}


async def sample_runner(state, emit, *, stream):
    await emit('progress', {'node': 'fixture_search', 'label': '测试检索', 'status': 'running',
                            'completed': 0, 'total': 1, 'percent': 0})
    # 即便业务错误地发出了 delta，非流式策略也必须由任务层统一拦截。
    await emit('delta', {'text': '中文首段\n下一行'})
    await emit('delta', {'text': ' 😀 <script>只是文本</script>'})
    await emit('progress', {'node': 'fixture_search', 'label': '测试检索', 'status': 'done',
                            'completed': 1, 'total': 1, 'percent': 100})
    return completed('中文首段\n下一行 😀 <script>只是文本</script>')


def run_checks():
    passed = []
    with TemporaryDirectory() as temporary, ExitStack() as cleanup:
        cleanup.callback(logging.shutdown)
        # TestClient 使用内存 ASGI 传输；任何传统业务 HTTP 外连均应使测试失败。
        network = cleanup.enter_context(patch('socket.create_connection', side_effect=AssertionError('network forbidden')))
        requests = cleanup.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden')))
        root = Path(temporary)

        app = make_app(root, 'default')
        with TestClient(app) as client:
            page = client.get('/query.html')
            check.assertEqual(page.status_code, 200)
            check.assertIn('text/html', page.headers['content-type'])
            check.assertIn('EventSource', page.text)
            check.assertIn('session_id', page.text)
            check.assertEqual(client.get('/import.html').status_code, 200)
            paths = client.get('/openapi.json').json()['paths']
            check.assertTrue({'/query', '/stream/{session_id}', '/import.html', '/upload', '/status/{task_id}'} <= paths.keys())
            first = submit(client)
            path = '/stream/' + first['session_id']
            for _ in range(5):
                probe = client.head(path, params={'query_id': first['query_id']})
                check.assertEqual(probe.status_code, 204)
                check.assertEqual(probe.content, b'')
                check.assertEqual(probe.headers['cache-control'], 'no-store')
            with patch('app.customer_memory.api.check_session', side_effect=HTTPException(404)) as auth:
                check.assertEqual(client.head(path, params={'query_id': first['query_id']}).status_code, 404)
                auth.assert_awaited_once()
            check.assertEqual(client.head(path).status_code, 422)
            check.assertEqual(client.head(path, params={'query_id': str(UUID(int=0))}).status_code, 404)
            frames = collect(client, first)
            result = assert_stream(frames, first)
            check.assertEqual(result['status'], 'stub')
            check.assertEqual(result['mode'], 'stub')
            check.assertTrue(result.get('message'))
            check.assertFalse(any(frame['event'] == 'delta' for frame in frames))
            progress = [frame['data'] for frame in frames if frame['event'] == 'progress']
            check.assertEqual({item['node'] for item in progress}, BASE_NODES)
            check.assertEqual({item['node'] for item in progress if item['status'] == 'done'}, BASE_NODES)
            check.assertEqual(progress[-1]['percent'], 100)
            check.assertTrue(all(0 <= item['percent'] <= 100 for item in progress))
            captured = []
            async def inspect_stub_history(state, emit, *, stream):
                captured.append(deepcopy(state))
                return completed('测试回答')
            app.state.query_service.runner = inspect_stub_history
            second = submit(client, '后续问题', session_id=first['session_id'])
            assert_stream(collect(client, second), second)
            check.assertEqual(captured[0]['chat_history'], [{'role': 'user', 'content': 'PRIVATE_QUERY_TEST_问题'}])
            passed.append('页面与旧入口可访问；默认真实八节点主图进度完整；占位提示不污染对话历史')

            invalid = [{}, {'question': ''}, {'question': '   '}, {'question': 123},
                       {'question': 'a' * 4001}, {'question': '有效', 'stream': 'false'},
                       {'question': '有效', 'stream': 1}, {'question': '有效', 'session_id': 'bad id'},
                       {'question': '有效', 'chat_history': []}]
            for body in invalid:
                check.assertEqual(client.post('/query', json=body).status_code, 422)
            for session in ('', 'bad id', 'bad/id', 's' * 129, 123, True):
                check.assertEqual(client.post('/query', json={'query': '问题', 'session_id': session}).status_code, 422)
            check.assertEqual(client.get('/stream/bad session').status_code, 422)
            check.assertEqual(client.get('/stream/ordinary-but-unknown').status_code, 404)
            check.assertEqual(client.get('/stream/' + str(uuid4())).status_code, 404)
            check.assertEqual(client.get('/stream/' + first['session_id'], params={'query_id': 'bad'}).status_code, 422)
            model = QueryRequest(query='原问题')
            check.assertEqual(model.model_dump(), {'query': '原问题', 'session_id': None, 'is_stream': False})
            legacy = QueryRequest(question='旧字段', stream=True, session_id='000015_hybrid')
            check.assertEqual(legacy.model_dump(), {'query': '旧字段', 'session_id': '000015_hybrid', 'is_stream': True})
            check.assertEqual(QueryRequest(query='边界', session_id='s' * 128).session_id, 's' * 128)
            schema = client.get('/openapi.json').json()['components']['schemas']['QueryRequest']
            check.assertEqual(set(schema['properties']), {'query', 'session_id', 'is_stream'})
            check.assertEqual(set(schema['required']), {'query'})
            check.assertIs(schema['properties']['is_stream']['default'], False)
            check.assertEqual({part['type'] for part in schema['properties']['session_id']['anyOf']}, {'string', 'null'})
            check.assertTrue(all(schema['properties'][name].get('description') for name in schema['properties']))
            passed.append('QueryRequest三字段与OpenAPI描述、默认非流式、必填query、字符串session及严格输入校验')

        app = make_app(root, 'encoding', sample_runner)
        with TestClient(app) as client:
            # 不传流式标记时直接获得完整答案；不假设客户端仍会打开 EventSource。
            for body in ({'query': '默认非流式'}, {'question': '兼容字段默认非流式', 'session_id': None}):
                response = client.post('/query', json=body)
                check.assertEqual(response.status_code, 200)
                result = response.json()
                check.assertEqual(result['status'], 'completed')
                check.assertIn('中文首段', result['answer'])
                check.assertEqual(str(UUID(result['session_id'])), result['session_id'])
                events = collect(client, result)
                check.assertFalse(any(event['event'] == 'delta' for event in events))
            explicit = client.post('/query', json={'query': '显式流式', 'is_stream': True})
            check.assertEqual(explicit.status_code, 202)
            assert_stream(collect(client, explicit.json()), explicit.json())
            for streaming in (True, False):
                accepted = submit(client, stream=streaming)
                probe = client.head('/stream/' + accepted['session_id'], params={'query_id': accepted['query_id']})
                check.assertEqual(probe.status_code, 204 if streaming else 404)
                frames = collect(client, accepted)
                result = assert_stream(frames, accepted)
                deltas = [frame['data']['text'] for frame in frames if frame['event'] == 'delta']
                if streaming:
                    check.assertEqual(''.join(deltas), result['answer'])
                else:
                    check.assertEqual(deltas, [])
                check.assertIn('\n', result['answer'])
                check.assertIn('😀', result['answer'])
                check.assertEqual(result['status'], 'completed')
                check.assertEqual([frame['event'] for frame in frames].count('progress'), 2)
            passed.append('默认非流式200、显式流式202、SSE中文/换行/emoji及唯一终态，false不产生delta')

        entered, release, returned = Event(), Event(), Event()
        captured, responses, failures = [], [], []
        async def isolated_runner(state, emit, *, stream):
            captured.append(deepcopy(state))
            if state['original_question'] == 'PRIVATE_QUERY_TEST_A1':
                entered.set()
                while not release.is_set():
                    await asyncio.sleep(0.005)
            return completed('回答:' + state['original_question'])
        app = make_app(root, 'isolation', isolated_runner)
        with TestClient(app) as client:
            session_a, session_b = str(uuid4()), str(uuid4())
            def post_pending():
                try:
                    responses.append(submit(client, 'PRIVATE_QUERY_TEST_A1', session_id=session_a))
                except BaseException as error:
                    failures.append(error)
                finally:
                    returned.set()
            worker = Thread(target=post_pending)
            worker.start()
            try:
                check.assertTrue(entered.wait(5))
                check.assertTrue(returned.wait(2), 'POST 等待了推理完成，没有立即返回任务确认')
                check.assertEqual(failures, [])
                check.assertFalse(release.is_set())
                check.assertEqual(client.post('/query', json={'session_id': session_a, 'question': '重复提交'}).status_code, 409)
                other = submit(client, 'PRIVATE_QUERY_TEST_B1', session_id=session_b)
                other_final = assert_stream(collect(client, other), other)
                check.assertEqual(other_final['answer'], '回答:PRIVATE_QUERY_TEST_B1')
                check.assertEqual(client.head('/stream/' + session_a, params={'query_id': other['query_id']}).status_code, 404)
                check.assertEqual(client.get('/stream/' + session_a, params={'query_id': other['query_id']}).status_code, 404)
            finally:
                release.set()
                worker.join(5)
            check.assertFalse(worker.is_alive())
            first = responses[0]
            assert_stream(collect(client, first), first)
            second = submit(client, 'PRIVATE_QUERY_TEST_A2', session_id=session_a)
            assert_stream(collect(client, second, query_id=False), second)
            current = next(item for item in captured if item['original_question'] == 'PRIVATE_QUERY_TEST_A2')
            check.assertEqual(current['chat_history'], [
                {'role': 'user', 'content': 'PRIVATE_QUERY_TEST_A1'},
                {'role': 'assistant', 'content': '回答:PRIVATE_QUERY_TEST_A1'}])
            check.assertEqual(current['task_id'], second['query_id'])
            check.assertEqual(current['query_execution_mode'], 'stub')
            check.assertEqual(next(item for item in captured if item['session_id'] == session_b)['chat_history'], [])
            # 上一轮订阅与第二轮独立，带旧 query_id 的请求不能误读新问题。
            old = assert_stream(collect(client, first), first)
            check.assertEqual(old['answer'], '回答:PRIVATE_QUERY_TEST_A1')
            passed.append('POST 立即确认、未订阅也执行；同会话409、跨会话并行、两轮 query_id 与历史隔离')

        finished = Event()
        async def late_runner(state, emit, *, stream):
            result = await sample_runner(state, emit, stream=stream)
            finished.set()
            return result
        app = make_app(root, 'replay', late_runner)
        with TestClient(app) as client:
            accepted = submit(client)
            check.assertTrue(finished.wait(5), '没有订阅时后台任务没有执行')
            frames = collect(client, accepted)
            assert_stream(frames, accepted)
            checkpoint = frames[2]['id']
            resumed = collect(client, accepted, headers={'Last-Event-ID': checkpoint})
            assert_stream(resumed, accepted)
            check.assertEqual(resumed[1:], frames[3:])
            terminal = collect(client, accepted, headers={'Last-Event-ID': frames[-1]['id']})
            assert_stream(terminal, accepted, expect_final=False)
            check.assertEqual(len(terminal), 1)
            for cursor in ('broken', str(uuid4()) + ':1', accepted['query_id'] + ':99999'):
                check.assertEqual(client.get('/stream/' + accepted['session_id'],
                    params={'query_id': accepted['query_id']}, headers={'Last-Event-ID': cursor}).status_code, 400)
            # 各监听者从独立游标读取，不互相消费队列中的事件。
            check.assertEqual(collect(client, accepted), frames)
            passed.append('完成后再订阅不丢事件、独立监听回放、Last-Event-ID 续传不重复及游标校验')

        async def failing_runner(state, emit, *, stream):
            raise RuntimeError('PRIVATE_EXCEPTION_TOKEN_不应出现在响应或日志')
        app = make_app(root, 'failure', failing_runner)
        with TestClient(app) as client:
            accepted = submit(client)
            final = assert_stream(collect(client, accepted), accepted)
            check.assertEqual(final['status'], 'failed')
            check.assertEqual(final['error_code'], 'QUERY_FAILED')
            check.assertNotIn('PRIVATE_EXCEPTION_TOKEN', json.dumps(final))
        cancelled = Event()
        async def timeout_runner(state, emit, *, stream):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        app = make_app(root, 'timeout', timeout_runner, timeout_seconds=0.05)
        with TestClient(app) as client:
            accepted = submit(client)
            final = assert_stream(collect(client, accepted), accepted)
            check.assertEqual(final['status'], 'failed')
            check.assertEqual(final['error_code'], 'QUERY_TIMEOUT')
            check.assertTrue(cancelled.wait(2))
        passed.append('异常和超时均结束为安全 failed final；超时取消推理，异常正文不外泄')

        async def overflowing_runner(state, emit, *, stream):
            for _ in range(10):
                await emit('delta', {'text': '测试片段'})
            return completed('不应成功')
        app = make_app(root, 'bounded', overflowing_runner, max_events=4, max_sessions=1)
        with TestClient(app) as client:
            accepted = submit(client)
            frames = collect(client, accepted)
            final = assert_stream(frames, accepted)
            check.assertEqual(len(frames) - 1, 4)
            check.assertEqual(final['status'], 'failed')
            check.assertEqual(final['error_code'], 'EVENT_BUFFER_LIMIT')
            check.assertEqual(client.post('/query', json={'question': '新会话'}).status_code, 503)
        passed.append('事件缓冲达到上限保留既有事件并发出失败终态；会话容量限制生效')

        history_lengths = []
        async def history_runner(state, emit, *, stream):
            history_lengths.append(len(state['chat_history']))
            return completed('短回答')
        app = make_app(root, 'history', history_runner)
        with TestClient(app) as client:
            session = str(uuid4())
            for index in range(12):
                accepted = submit(client, f'第{index}轮', session_id=session, stream=False)
                assert_stream(collect(client, accepted), accepted)
            check.assertEqual(history_lengths[:3], [0, 2, 4])
            check.assertEqual(history_lengths[-1], 20)
            check.assertLessEqual(max(history_lengths), 20)
        passed.append('多轮历史有界，当前问题不重复注入 history，状态按轮独立构建')

        running, stopped = Event(), Event()
        async def shutdown_runner(state, emit, *, stream):
            running.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()
        app = make_app(root, 'shutdown', shutdown_runner)
        with TestClient(app) as client:
            submit(client)
            check.assertTrue(running.wait(5))
        check.assertTrue(stopped.wait(2), '应用关闭后后台推理仍未取消')
        passed.append('FastAPI lifespan 关闭时取消并等待后台任务，没有悬挂推理')

        logs = '\n'.join(path.read_text(encoding='utf-8') for path in root.rglob('*.log'))
        for secret in ('PRIVATE_QUERY_TEST', 'PRIVATE_EXCEPTION_TOKEN', '只是文本'):
            check.assertNotIn(secret, logs)
        check.assertIn('RuntimeError', logs)
        check.assertIn('位置=', logs)
        network.assert_not_called()
        requests.assert_not_called()
        passed.append('日志包含生命周期和异常位置、不含问题/答案/异常秘密；零业务网络调用')
    for message in passed:
        print('PASS:', message)
    print('PASS groups:', len(passed))


if __name__ == '__main__':
    run_checks()
