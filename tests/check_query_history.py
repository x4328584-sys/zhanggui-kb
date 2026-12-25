"""查询新协议与持久历史集成测试；使用可跨应用复用的异步存储替身。"""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from fastapi import HTTPException
from httpx import Response
from check_query_web_service import (
    assert_stream, check, collect, completed, make_app, parse_sse, submit,
)
from kb.web.query_history import MongoHistoryStore
from kb.web.query_service import QueryRequest, QueryService
from check_history_tools import Client as FakeMongoClient


class MemoryHistoryStore:
    """实现公开存储协议；backing 模拟服务重启后仍保留的 Mongo 文档。"""
    configured = True

    def __init__(self, backing=None):
        self.backing = backing if backing is not None else {}
        self.calls = []
        self.completed_results = []
        self.fail_at = set()
        self.gates = {}
        self.closed = False

    async def _before(self, operation):
        self.calls.append(operation)
        if operation in self.fail_at:
            raise RuntimeError('PRIVATE_HISTORY_SECRET_包含凭据的数据库错误')
        if operation in self.gates:
            entered, release = self.gates[operation]
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.005)

    async def load_history(self, session_id, limit=50):
        await self._before('load')
        return deepcopy(self.backing.get(session_id, [])[-limit:])

    @staticmethod
    def _message(session_id, query_id, role, text):
        timestamp = int(datetime.now(timezone.utc).timestamp() * 1000)
        iso = datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat()
        return {'_id': query_id + ':' + role, 'id': query_id + ':' + role,
                'session_id': session_id, 'query_id': query_id, 'role': role,
                'text': text, 'content': text, 'ts': timestamp, 'created_at': iso,
                'rewritten_query': '', 'item_names': []}

    async def save_message(self, session_id, role, text, *, query_id=None,
                           rewritten_query='', item_names=None, ts=None):
        await self._before('save')
        turn = query_id or str(uuid4())
        rows = self.backing.setdefault(session_id, [])
        existing = next((row for row in rows if row['id'] == turn + ':' + role), None)
        if existing is None:
            existing = self._message(session_id, turn, role, text)
            if ts is not None:
                existing.update(ts=ts, created_at=datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat())
            rows.append(existing)
        existing.update(text=text, content=text, rewritten_query=rewritten_query,
                        item_names=deepcopy(item_names or []))
        return existing['_id']

    async def update_user_context(self, session_id, query_id, *, text, rewritten_query, item_names):
        await self._before('update_user_context')
        current = next((row for row in self.backing.get(session_id, []) if row['id'] == query_id + ':user'), None)
        text = current['text'] if current is not None else text
        await self.save_message(session_id, 'user', text, query_id=query_id,
                                rewritten_query=rewritten_query, item_names=item_names)

    async def append_user(self, session_id, query_id, content):
        await self._before('append')
        rows = self.backing.setdefault(session_id, [])
        if not any(row['id'] == query_id + ':user' for row in rows):
            rows.append(self._message(session_id, query_id, 'user', content))

    async def complete_turn(self, session_id, query_id, metadata, result):
        self.completed_results.append(deepcopy(result))
        await self._before('complete')
        rows = self.backing.setdefault(session_id, [])
        user = next(row for row in rows if row['id'] == query_id + ':user')
        user.update(deepcopy(metadata), status=result['status'])
        if result['status'] in {'completed', 'needs_clarification'} and result.get('answer'):
            answer = self._message(session_id, query_id, 'assistant', result['answer'])
            answer.update(deepcopy(metadata), citations=deepcopy(result.get('citations', [])),
                          images=deepcopy(result.get('images', [])), status=result['status'])
            if not any(row['id'] == answer['id'] for row in rows):
                rows.append(answer)

    async def clear_session(self, session_id):
        await self._before('clear')
        return len(self.backing.pop(session_id, []))

    async def close(self):
        self.calls.append('close')
        self.closed = True


def threaded(call):
    """在真实 TestClient 线程中发请求，以闸门验证等待/互斥而非依赖耗时猜测。"""
    returned, results, errors = Event(), [], []
    def target():
        try:
            results.append(call())
        except BaseException as error:
            errors.append(error)
        finally:
            returned.set()
    worker = Thread(target=target)
    worker.start()
    return worker, returned, results, errors


def finish_thread(task):
    worker, returned, results, errors = task
    worker.join(5)
    check.assertFalse(worker.is_alive())
    check.assertTrue(returned.is_set())
    check.assertEqual(errors, [])
    check.assertEqual(len(results), 1)
    return results[0]


async def history_runner(state, emit, *, stream):
    await emit('progress', {'node': 'fixture', 'label': '历史协议测试', 'status': 'running',
                           'completed': 0, 'total': 1, 'percent': 0,
                           'done_list': [], 'running_list': ['fixture']})
    await emit('delta', {'text': 'PRIVATE_HISTORY_完整回答'})
    await emit('progress', {'node': 'fixture', 'label': '历史协议测试', 'status': 'done',
                           'completed': 1, 'total': 1, 'percent': 100,
                           'done_list': ['fixture'], 'running_list': []})
    return {**completed('PRIVATE_HISTORY_完整回答'),
            '_history': {'rewritten_query': 'PRIVATE_HISTORY_改写问题', 'item_names': ['网关']},
            'done_list': ['fixture']}


async def await_event(event):
    async def waiting():
        while not event.is_set():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(waiting(), timeout=3)


def run_checks():
    passed = []
    with TemporaryDirectory() as temporary, ExitStack() as cleanup:
        cleanup.callback(logging.shutdown)
        network = cleanup.enter_context(patch('socket.create_connection', side_effect=AssertionError('network forbidden')))
        requests = cleanup.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden')))
        root = Path(temporary)

        backing, sid = {}, str(uuid4())
        store = MemoryHistoryStore(backing)
        app = make_app(root, 'protocol', history_runner, history_store=store)
        with TestClient(app) as client:
            check.assertEqual(client.get('/chat.html').status_code, 200)
            check.assertEqual(client.get('/query.html').status_code, 200)
            check.assertEqual(client.get('/health').status_code, 200)
            response = client.post('/query', json={'session_id': sid, 'query': 'PRIVATE_HISTORY_原始问题', 'is_stream': False})
            check.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            check.assertEqual(result['answer'], 'PRIVATE_HISTORY_完整回答')
            check.assertEqual(result['done_list'], ['fixture'])
            check.assertEqual(result['message'], '处理完成！')
            check.assertTrue(result['history_persisted'])
            check.assertNotIn('_history', result)
            frames = collect(client, result)
            final = assert_stream(frames, result)
            check.assertFalse(any(frame['event'] == 'delta' for frame in frames))
            check.assertTrue(final['history_persisted'])
            for event in frames:
                if event['event'] == 'progress':
                    check.assertIsInstance(event['data']['done_list'], list)
                    check.assertIsInstance(event['data']['running_list'], list)
            # 旧字段兼容且严格布尔校验，新字段空白或非法类型仍应拒绝。
            accepted = submit(client, '兼容旧字段')
            check.assertEqual(accepted['message'], '结果正在处理中...')
            assert_stream(collect(client, accepted), accepted)
            for body in ({'query': '', 'is_stream': True}, {'query': '问题', 'is_stream': 'false'},
                         {'query': 23, 'is_stream': True}):
                check.assertEqual(client.post('/query', json=body).status_code, 422)
            history = client.get('/history/' + sid).json()
            check.assertTrue(history['history_persisted'])
            check.assertEqual(history['items'], history['history'])
            check.assertEqual([row['role'] for row in history['history']], ['user', 'assistant'])
            required = {'_id', 'session_id', 'role', 'text', 'ts', 'rewritten_query', 'item_names'}
            for row in history['history']:
                check.assertTrue(required <= row.keys())
                check.assertEqual(row['rewritten_query'], 'PRIVATE_HISTORY_改写问题')
                check.assertEqual(row['item_names'], ['网关'])
                check.assertEqual(row['text'], row['content'])
                check.assertIs(type(row['ts']), int)
                check.assertEqual(datetime.fromisoformat(row['created_at']).timestamp(), row['ts'] / 1000)
            # 普通字符串会话贯穿所有接口，不能只让POST接受而在SSE/历史路径仍要求UUID。
            plain_session = '000015_hybrid'
            response = client.post('/query', json={'query': '普通会话的问题', 'session_id': plain_session})
            check.assertEqual(response.status_code, 200)
            result = response.json()
            check.assertEqual(result['session_id'], plain_session)
            check.assertTrue(result['history_persisted'])
            check.assertEqual(assert_stream(collect(client, result), result), result)
            plain_history = client.get('/history/' + plain_session)
            check.assertEqual(plain_history.status_code, 200)
            check.assertEqual(len(plain_history.json()['items']), 2)
            check.assertTrue(all(row['session_id'] == plain_session for row in plain_history.json()['items']))
            streamed = submit(client, '普通会话的第二轮', session_id=plain_session, stream=True)
            assert_stream(collect(client, streamed), streamed)
            check.assertEqual(len(client.get('/history/' + plain_session).json()['items']), 4)
            cleared = client.delete('/history/' + plain_session)
            check.assertEqual(cleared.status_code, 200)
            check.assertEqual(cleared.json()['deleted_count'], 4)
            check.assertEqual(client.get('/history/' + plain_session).json()['items'], [])
            check.assertEqual(len(client.get('/history/' + sid).json()['items']), 2)
            for bad_session in ('bad session', 'bad!session'):
                check.assertEqual(client.get('/history/' + bad_session).status_code, 422)
                check.assertEqual(client.delete('/history/' + bad_session).status_code, 422)
            passed.append('新旧提交字段与默认非流式、普通字符串session贯穿SSE/历史/清空、进度和元数据契约')
        check.assertTrue(store.closed)

        class ConfirmationStore(MemoryHistoryStore):
            def __init__(self, fail_first=False):
                super().__init__()
                self.fail_first = fail_first
                self.confirmations = []

            async def update_user_context(self, session_id, query_id, *, text, rewritten_query, item_names):
                before = deepcopy(self.backing.get(session_id, []))
                self.confirmations.append((session_id, query_id, text, rewritten_query, before))
                if self.fail_first:
                    self.fail_first = False
                    raise RuntimeError('PRIVATE_HISTORY_SECRET_确认节点首次保存失败')
                await super().update_user_context(session_id, query_id, text=text,
                                                  rewritten_query=rewritten_query, item_names=item_names)

        node_store = ConfirmationStore()
        app = make_app(root, 'real-confirmation', history_store=node_store)
        with TestClient(app) as client:
            question = 'PRIVATE_HISTORY_真实主图原问题'
            response = client.post('/query', json={'query': question, 'is_stream': False})
            check.assertEqual(response.status_code, 200)
            result = response.json()
            check.assertEqual(result['status'], 'stub')
            check.assertTrue(result['history_persisted'])
            rows = client.get('/history/' + result['session_id']).json()['items']
            check.assertEqual(len(rows), 1)
            check.assertEqual(rows[0]['role'], 'user')
            check.assertEqual(rows[0]['query_id'], result['query_id'])
            check.assertEqual(rows[0]['text'], question)
            check.assertEqual(rows[0]['rewritten_query'], question)
            check.assertEqual(len(node_store.confirmations), 1)
            confirmed_session, qid, original, rewritten, before = node_store.confirmations[0]
            check.assertEqual((confirmed_session, qid, original, rewritten),
                              (result['session_id'], result['query_id'], question, question))
            check.assertEqual(len(before), 1, '确认节点之前Web应已保存本轮唯一原始用户消息')
            check.assertEqual(before[0]['query_id'], result['query_id'])
            check.assertEqual(before[0]['rewritten_query'], '')
            check.assertEqual(rows[0]['ts'], before[0]['ts'])
            check.assertLess(node_store.calls.index('append'), node_store.calls.index('update_user_context'))
            check.assertLess(node_store.calls.index('update_user_context'), node_store.calls.index('complete'))
            assert_stream(collect(client, result), result)

        node_store = ConfirmationStore(fail_first=True)
        app = make_app(root, 'confirmation-failure', history_store=node_store)
        with TestClient(app) as client:
            question = 'PRIVATE_HISTORY_确认保存失败仍保留原问题'
            response = client.post('/query', json={'query': question, 'is_stream': False})
            check.assertEqual(response.status_code, 503)
            result = response.json()
            check.assertEqual(result['error_code'], 'HISTORY_UNAVAILABLE')
            check.assertFalse(result['history_persisted'])
            check.assertEqual(result['status'], 'failed')
            events = collect(client, result)
            check.assertEqual(assert_stream(events, result), result)
            check.assertEqual(sum(event['event'] == 'error' for event in events), 1)
            check.assertNotIn('PRIVATE_HISTORY_SECRET', json.dumps(events))
            rows = client.get('/history/' + result['session_id']).json()['items']
            check.assertEqual(len(rows), 1)
            check.assertEqual(rows[0]['text'], question)
            check.assertEqual(rows[0]['query_id'], result['query_id'])
            check.assertEqual(rows[0]['rewritten_query'], '')
            check.assertNotIn('complete', node_store.calls)
            # 故障仅注入一次，下一轮可以恢复；旧原问题保留，仍以各自query_id隔离。
            retry = client.post('/query', json={'query': '恢复后的新问题', 'is_stream': False,
                                               'session_id': result['session_id']})
            check.assertEqual(retry.status_code, 200)
            check.assertTrue(retry.json()['history_persisted'])
            rows = client.get('/history/' + result['session_id']).json()['items']
            check.assertEqual(len(rows), 2)
            check.assertEqual(len({row['query_id'] for row in rows}), 2)
            check.assertEqual(rows[-1]['rewritten_query'], '恢复后的新问题')
        passed.append('真实默认主图与Web共用历史：先append后同轮确认回填不重复，节点写失败保留原问题并安全终止')

        captured = []
        async def resumed_runner(state, emit, *, stream):
            captured.append(deepcopy(state))
            return completed('第二轮回答')
        restored_store = MemoryHistoryStore(backing)
        app = make_app(root, 'restore', resumed_runner, history_store=restored_store)
        with TestClient(app) as client:
            restored = client.get('/history/' + sid).json()['history']
            check.assertEqual(len(restored), 2)
            response = client.post('/query', json={'session_id': sid, 'query': '新的问题', 'is_stream': False})
            check.assertEqual(response.status_code, 200)
            check.assertTrue(response.json()['history_persisted'])
            check.assertEqual([row['role'] for row in captured[0]['chat_history']], ['user', 'assistant'])
            check.assertEqual(captured[0]['chat_history'][0]['content'], 'PRIVATE_HISTORY_原始问题')
            check.assertNotIn('新的问题', str(captured[0]['chat_history']))
            check.assertEqual(len(client.get('/history/' + sid).json()['history']), 4)
            passed.append('重建 QueryService 后从持久存储恢复历史，下一轮模型输入携带先前对话')

            seeded, isolated = str(uuid4()), str(uuid4())
            backing[seeded] = [MemoryHistoryStore._message(seeded, str(uuid4()), 'user', f'记录{index}') for index in range(65)]
            backing[isolated] = [MemoryHistoryStore._message(isolated, str(uuid4()), 'user', '另一会话')]
            check.assertEqual(len(client.get('/history/' + seeded).json()['history']), 50)
            check.assertEqual([row['text'] for row in client.get('/history/' + seeded, params={'limit': 3}).json()['history']],
                             ['记录62', '记录63', '记录64'])
            for limit in (0, -1, 201, 'bad'):
                check.assertEqual(client.get('/history/' + seeded, params={'limit': limit}).status_code, 422)
            check.assertEqual(client.get('/history/bad session').status_code, 422)
            removed = client.delete('/history/' + seeded)
            check.assertEqual(removed.status_code, 200)
            check.assertEqual(removed.json()['deleted_count'], 65)
            check.assertEqual(removed.json()['message'], 'History cleared')
            check.assertEqual(client.get('/history/' + seeded).json()['history'], [])
            check.assertEqual(len(client.get('/history/' + isolated).json()['history']), 1)
            check.assertEqual(client.delete('/history/' + seeded).json()['deleted_count'], 0)
            passed.append('历史默认50条、limit上下限、时间顺序、会话隔离与幂等清空')

        # 加载/写入失败不可假称已持久化，也不能泄露驱动错误正文。
        for operation in ('load', 'append', 'clear'):
            broken = MemoryHistoryStore()
            broken.fail_at.add(operation)
            app = make_app(root, 'fail-' + operation, history_runner, history_store=broken)
            with TestClient(app) as client:
                if operation == 'clear':
                    response = client.delete('/history/' + str(uuid4()))
                else:
                    response = client.post('/query', json={'query': 'PRIVATE_HISTORY_不应成功', 'is_stream': True})
                check.assertEqual(response.status_code, 503, response.text)
                check.assertNotIn('PRIVATE_HISTORY_SECRET', response.text)
                if operation == 'load':
                    check.assertEqual(client.get('/history/' + str(uuid4())).status_code, 503)
        broken = MemoryHistoryStore()
        broken.fail_at.add('complete')
        app = make_app(root, 'fail-complete', history_runner, history_store=broken)
        with TestClient(app) as client:
            accepted = submit(client)
            events = collect(client, accepted)
            result = assert_stream(events, accepted)
            check.assertEqual(result['status'], 'failed')
            check.assertFalse(result['history_persisted'])
            check.assertTrue(any(event['event'] == 'error' for event in events))
            check.assertNotIn('PRIVATE_HISTORY_SECRET', json.dumps(events))
        passed.append('已配置存储的读取/写入/清空故障返回503或error+failed，绝不静默退回内存成功')

        # 不能先存入成功助手记录，再因无法序列化/推送终态而向用户报告失败。
        for case, answer, expected_code in (
            ('oversized', 'X' * 70000, 'EVENT_BUFFER_LIMIT'),
            ('invalid-type', ['PRIVATE_HISTORY_非法列表答案'], 'QUERY_FAILED'),
        ):
            for streaming in (True, False):
                store = MemoryHistoryStore()
                async def invalid_result_runner(state, emit, *, stream, value=answer):
                    return {**completed(value), '_history': {'rewritten_query': '改写', 'item_names': ['网关']}}
                app = make_app(root, case + '-' + str(streaming), invalid_result_runner, history_store=store)
                with TestClient(app) as client:
                    response = client.post('/query', json={'query': '结果校验', 'is_stream': streaming})
                    check.assertEqual(response.status_code, 202 if streaming else 500)
                    received = response.json()
                    events = collect(client, received)
                    final = assert_stream(events, received)
                    check.assertEqual(final['status'], 'failed')
                    check.assertEqual(final['error_code'], expected_code)
                    error_events = [event['data'] for event in events if event['event'] == 'error']
                    check.assertEqual(len(error_events), 1)
                    check.assertEqual(error_events[0]['error'], error_events[0]['message'])
                    if not streaming:
                        check.assertEqual(final, received)
                    check.assertTrue(all(result['status'] == 'failed' for result in store.completed_results),
                                     '无法输出的结果曾以成功状态传入历史完成写入')
                    persisted = client.get('/history/' + received['session_id']).json()['items']
                    check.assertFalse(any(row['role'] == 'assistant' for row in persisted),
                                      '最终返回失败，历史中却已经保存成功助手回答')
                    check.assertFalse(any(row.get('status') == 'completed' for row in persisted))
            passed.append('超大答案先判EVENT_BUFFER_LIMIT，HTTP/SSE失败与历史一致' if case == 'oversized'
                          else '非法answer类型在归档前拒绝，HTTP/SSE失败且不保存成功助手记录')

        store = MemoryHistoryStore()
        load_entered, load_release = Event(), Event()
        store.gates['load'] = (load_entered, load_release)
        app = make_app(root, 'races', history_runner, history_store=store)
        with TestClient(app) as client:
            session = str(uuid4())
            task = threaded(lambda: client.post('/query', json={'session_id': session, 'query': '加载中问题', 'is_stream': True}))
            try:
                check.assertTrue(load_entered.wait(5))
                check.assertEqual(client.post('/query', json={'session_id': session, 'query': '第二个问题'}).status_code, 409)
                check.assertEqual(client.delete('/history/' + session).status_code, 409)
            finally:
                load_release.set()
            accepted_response = finish_thread(task)
            check.assertEqual(accepted_response.status_code, 202)
            accepted = accepted_response.json()
            assert_stream(collect(client, accepted), accepted)
            store.gates.pop('load')
            clear_entered, clear_release = Event(), Event()
            store.gates['clear'] = (clear_entered, clear_release)
            task = threaded(lambda: client.delete('/history/' + session))
            try:
                check.assertTrue(clear_entered.wait(5))
                check.assertEqual(client.post('/query', json={'session_id': session, 'query': '清理中问题'}).status_code, 409)
                check.assertEqual(client.delete('/history/' + session).status_code, 409)
            finally:
                clear_release.set()
            check.assertEqual(finish_thread(task).status_code, 200)
            check.assertEqual(client.get('/history/' + session).json()['history'], [])
            passed.append('同会话在持久历史加载/清空期间保持互斥，交叉提交与重复清理409')

        for streaming in (True, False):
            store = MemoryHistoryStore()
            write_entered, write_release = Event(), Event()
            store.gates['complete'] = (write_entered, write_release)
            app = make_app(root, 'write-order-' + str(streaming), history_runner, history_store=store)
            with TestClient(app) as client:
                task = threaded(lambda: client.post('/query', json={'query': '写入顺序测试', 'is_stream': streaming}))
                try:
                    check.assertTrue(write_entered.wait(5))
                    if streaming:
                        response = finish_thread(task)
                        check.assertEqual(response.status_code, 202)
                        accepted = response.json()
                        task = threaded(lambda: client.get('/stream/' + accepted['session_id'], params={'query_id': accepted['query_id']}))
                    check.assertFalse(task[1].wait(0.05), '历史写入尚未结束却已返回最终成功')
                finally:
                    write_release.set()
                response = finish_thread(task)
                if streaming:
                    from check_query_web_service import parse_sse
                    result = assert_stream(parse_sse(response), accepted)
                else:
                    check.assertEqual(response.status_code, 200)
                    result = response.json()
                check.assertTrue(result['history_persisted'])
                check.assertEqual(len(next(iter(store.backing.values()))), 2)
        passed.append('流式final与非流式200都等待持久写入完成，成功信号不会早于存档')

        async def close_during_commit():
            entered, release = Event(), Event()
            class FinishingStore(MemoryHistoryStore):
                async def complete_turn(self, session_id, query_id, metadata, result):
                    entered.set()
                    cancelled = False
                    try:
                        await await_event(release)
                    except asyncio.CancelledError:
                        # 模仿 Mongo 线程已经执行，取消只能在真实写入结束后传回调用方。
                        cancelled = True
                        await await_event(release)
                    await super().complete_turn(session_id, query_id, metadata, result)
                    if cancelled:
                        raise asyncio.CancelledError
            store = FinishingStore()
            service = QueryService(runner=history_runner, history_store=store, execution_mode='stub')
            accepted = await service.submit(QueryRequest(query='关闭时提交结果', is_stream=True))
            await await_event(entered)
            events = service.subscribe(accepted['session_id'], accepted['query_id'])
            closing = asyncio.create_task(service.close())
            try:
                await asyncio.sleep(0.02)
                check.assertFalse(closing.done(), '关闭未等待正在执行的历史写入')
            finally:
                release.set()
            await asyncio.wait_for(closing, timeout=3)
            wire = ''.join([frame async for frame in events])
            frames = parse_sse(Response(200, text=wire, headers={'content-type': 'text/event-stream'}))
            final = assert_stream(frames, accepted)
            rows = store.backing[accepted['session_id']]
            check.assertTrue(any(row['role'] == 'assistant' and row['status'] == 'completed' for row in rows))
            check.assertEqual(final['status'], 'completed', '历史写入成功后不能再向用户报告取消失败')
            check.assertTrue(final['history_persisted'])
            check.assertLess(store.calls.index('complete'), store.calls.index('close'))
        asyncio.run(close_during_commit())
        passed.append('关闭发生于历史提交期间时等待提交完成，已存成功回答与最终成功事件一致')

        async def close_during_history_read():
            entered, release = Event(), Event()
            class BlockingReadStore(MemoryHistoryStore):
                async def load_history(self, session_id, limit=50):
                    self.calls.append('load')
                    entered.set()
                    try:
                        await await_event(release)
                    except asyncio.CancelledError:
                        # 真实 Mongo 在线程中执行，取消协程不等于停止驱动操作。
                        await await_event(release)
                        raise
                    return []
            store = BlockingReadStore()
            service = QueryService(history_store=store, execution_mode='stub')
            session = str(uuid4())
            reading = asyncio.create_task(service.get_history(session))
            await await_event(entered)
            closing = asyncio.create_task(service.close())
            try:
                await asyncio.sleep(0.02)
                check.assertFalse(closing.done(), '关闭未等待已经开始的历史读取')
                check.assertFalse(store.closed)
                with check.assertRaises(HTTPException) as error:
                    await service.get_history(session)
                check.assertEqual(error.exception.status_code, 503)
                check.assertEqual(store.calls.count('load'), 1)
            finally:
                release.set()
                await asyncio.wait_for(asyncio.gather(reading, closing, return_exceptions=True), timeout=3)
            check.assertTrue(store.closed)
            before = list(store.calls)
            with check.assertRaises(HTTPException) as error:
                await service.get_history(session)
            check.assertEqual(error.exception.status_code, 503)
            check.assertEqual(store.calls, before, '关闭后的历史请求重新触发了数据库连接')
        asyncio.run(close_during_history_read())
        passed.append('关闭等待在途历史GET，关闭中及关闭后的GET均503且不重新触发存储连接')

        # 同时验证真实 Mongo 适配器调用，避免仅测试替身后遗漏索引、过滤和公开字段转换。
        mongo_client = FakeMongoClient()
        collection = mongo_client['test_db']['history']
        identifier, turn = str(uuid4()), str(uuid4())
        async def mongo_adapter_checks(factory):
            store = MongoHistoryStore(uri='mongodb://PRIVATE_HISTORY_SECRET_uri', database='test_db', collection='history')
            factory.assert_not_called()
            await store.append_user(identifier, turn, 'PRIVATE_HISTORY_原问题')
            await store.append_user(identifier, turn, 'PRIVATE_HISTORY_原问题')
            identity = {'session_id': identifier, 'query_id': turn, 'role': 'user'}
            check.assertEqual(len(collection.rows), 1)
            for query, update, upsert in collection.writes[:2]:
                check.assertEqual(query, identity)
                check.assertTrue(upsert)
                check.assertIn('$setOnInsert', update)
            await store.complete_turn(identifier, turn,
                {'rewritten_query': '改写', 'item_names': ['网关']}, completed('PRIVATE_HISTORY_答案'))
            query, update, upsert = collection.writes[-1]
            check.assertEqual(query, {**identity, 'role': 'assistant'})
            check.assertTrue(upsert)
            check.assertEqual(update['$set']['item_names'], ['网关'])
            count = len(collection.rows)
            await store.complete_turn(identifier, turn, {}, {'status': 'stub', 'answer': '占位提示'})
            check.assertEqual(len(collection.rows), count)
            rows = await store.load_history(identifier, 3)
            check.assertTrue(all(query['session_id'] == identifier for query in collection.reads))
            check.assertEqual([row['role'] for row in rows], ['user', 'assistant'])
            for row in rows:
                check.assertNotIn('internal_secret', row)
                check.assertEqual(row['_id'], str(next(record['_id'] for record in collection.rows if record['role'] == row['role'])))
                check.assertEqual(row['id'], turn + ':' + row['role'])
                check.assertEqual(row['text'], row['content'])
                check.assertIs(type(row['ts']), int)
                check.assertIsInstance(row['created_at'], str)
            json.dumps(rows, ensure_ascii=False)
            check.assertEqual(await store.clear_session(identifier), 2)
            check.assertEqual(collection.rows, [])
            await store.close()
            await store.close()
        with patch('pymongo.MongoClient', return_value=mongo_client) as factory:
            asyncio.run(mongo_adapter_checks(factory))
            factory.assert_called_once()
        check.assertEqual(mongo_client.closed, 1)
        check.assertEqual(len(collection.indexes), 2)
        check.assertTrue(collection.indexes[0][1]['unique'])
        passed.append('真实Mongo适配器懒连接、唯一索引、幂等upsert、按会话过滤、公开字段转换及关闭')

        app = make_app(root, 'unconfigured')
        with TestClient(app) as client:
            session = str(uuid4())
            check.assertEqual(client.get('/history/' + session).status_code, 503)
            check.assertEqual(client.delete('/history/' + session).status_code, 503)
            response = client.post('/query', json={'query': '骨架运行', 'session_id': session, 'is_stream': False})
            check.assertEqual(response.status_code, 200)
            check.assertEqual(response.json()['status'], 'stub')
            check.assertFalse(response.json()['history_persisted'])
        logs = '\n'.join(path.read_text(encoding='utf-8') for path in root.rglob('*.log'))
        check.assertNotIn('PRIVATE_HISTORY_', logs)
        network.assert_not_called()
        requests.assert_not_called()
        passed.append('未配置Mongo时历史明确503、骨架结果标记未持久化；安全日志与零外连')
    for message in passed:
        print('PASS:', message)
    print('PASS groups:', len(passed))


if __name__ == '__main__':
    run_checks()
