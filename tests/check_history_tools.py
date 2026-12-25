"""公共历史工具的真实方法验证；内存 PyMongo 替身执行过滤/排序/upsert，不连接外网。"""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bson import ObjectId
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from kb.history import HistoryUnavailable, MongoHistoryStore
from kb.web.query_history import MongoHistoryStore as WebMongoHistoryStore
from workflow_logging import configure_logging


check = TestCase()


def matches(row, query):
    for key, expected in query.items():
        if key == '$or':
            if not any(matches(row, item) for item in expected):
                return False
        elif isinstance(expected, dict):
            for operator, value in expected.items():
                if operator == '$exists' and (key in row) != value:
                    return False
                if operator == '$type':
                    types = {'string': str, 'int': int, 'long': int, 'number': (int, float)}
                    if not isinstance(row.get(key), types[value]):
                        return False
        elif row.get(key) != expected:
            return False
    return True


class Cursor:
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    def sort(self, keys, direction=None):
        keys = [(keys, direction)] if isinstance(keys, str) else keys
        for name, direction in reversed(keys):
            self.rows.sort(key=lambda row: row[name], reverse=direction == -1)
        return self

    def limit(self, limit):
        self.rows = self.rows[:limit]
        return self

    def __iter__(self):
        return iter(self.rows)


class Collection:
    def __init__(self):
        self.rows, self.indexes, self.reads, self.writes = [], [], [], []

    def create_index(self, keys, **options):
        self.indexes.append((deepcopy(keys), deepcopy(options)))
        return options.get('name', 'test-index')

    def find(self, query, projection=None):
        self.reads.append(deepcopy(query))
        return Cursor([row for row in self.rows if matches(row, query)])

    def find_one(self, query, projection=None):
        return next((deepcopy(row) for row in self.rows if matches(row, query)), None)

    def update_one(self, query, update, upsert=False):
        self.writes.append((deepcopy(query), deepcopy(update), upsert))
        existing = next((row for row in self.rows if matches(row, query)), None)
        inserted = existing is None
        if inserted:
            if not upsert:
                return SimpleNamespace(upserted_id=None, modified_count=0, matched_count=0)
            existing = {'_id': ObjectId(), **deepcopy(query), **deepcopy(update.get('$setOnInsert', {}))}
            self.rows.append(existing)
        existing.update(deepcopy(update.get('$set', {})))
        return SimpleNamespace(upserted_id=existing['_id'] if inserted else None,
                               modified_count=1, matched_count=0 if inserted else 1)

    def find_one_and_update(self, query, update, *, upsert=False, return_document=None, **options):
        self.update_one(query, update, upsert=upsert)
        return self.find_one(query)

    def delete_many(self, query):
        before = len(self.rows)
        self.rows = [row for row in self.rows if not matches(row, query)]
        return SimpleNamespace(deleted_count=before - len(self.rows))


class Database:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection())


class Client:
    def __init__(self):
        self.databases, self.closed = {}, 0

    def __getitem__(self, name):
        return self.databases.setdefault(name, Database())

    def close(self):
        self.closed += 1


async def verify_tools(passed, client, factory):
    with patch.dict(os.environ):
        os.environ.pop('MONGODB_COLLECTION', None)
        store = MongoHistoryStore(uri='mongodb://PRIVATE_TOOL_SECRET_endpoint', database='tool_test')
    check.assertIs(WebMongoHistoryStore, MongoHistoryStore)
    factory.assert_not_called()
    timestamp = 1_700_000_000_123
    identifier = await store.save_message('session-a', 'user', 'PRIVATE_TOOL_TEXT_原问题',
        query_id='turn-1', rewritten_query='PRIVATE_TOOL_TEXT_改写', item_names=['网关'], ts=timestamp)
    collection = client['tool_test']['kb002']
    check.assertEqual(len(collection.rows), 1)
    raw = collection.rows[0]
    check.assertEqual(set(raw), {'_id', 'query_id', 'session_id', 'role', 'text', 'rewritten_query', 'item_names', 'ts'})
    check.assertEqual(identifier, str(raw['_id']))
    check.assertTrue(ObjectId.is_valid(identifier))
    check.assertIs(type(raw['ts']), int)
    check.assertEqual(raw['ts'], timestamp)
    check.assertNotIn('content', raw)
    check.assertNotIn('created_at', raw)
    index_by_name = {options['name']: (keys, options) for keys, options in collection.indexes}
    check.assertTrue(index_by_name['history_session_turn_role_v2'][1]['unique'])
    check.assertEqual(index_by_name['history_session_turn_role_v2'][1]['partialFilterExpression'],
                      {'query_id': {'$type': 'string'}})
    check.assertIn(('ts', -1), index_by_name['history_session_ts_v2'][0])
    passed.append('公共导出与默认kb002、真实六字段写入、ObjectId返回、Unix毫秒和部分唯一索引')

    same = await store.save_message('session-a', 'user', '更新原问题', query_id='turn-1',
                                    rewritten_query='更新改写', item_names=['网关2'], ts=timestamp + 9999)
    check.assertEqual(same, identifier)
    check.assertEqual(len(collection.rows), 1)
    check.assertEqual(collection.rows[0]['ts'], timestamp)
    await store.update_user_context('session-a', 'turn-1', text='最终问题', rewritten_query='完整问题', item_names=['网关3'])
    check.assertEqual(collection.rows[0]['ts'], timestamp)
    check.assertEqual(collection.rows[0]['text'], '更新原问题')
    check.assertEqual(collection.rows[0]['item_names'], ['网关3'])
    await store.update_user_context('session-a', 'node-first', text='节点先写', rewritten_query='', item_names=[])
    check.assertEqual(len(collection.rows), 2)
    check.assertEqual(collection.rows[-1]['query_id'], 'node-first')
    another_session = await store.save_message('session-b', 'user', '另一会话', query_id='turn-1')
    check.assertNotEqual(another_session, identifier)
    anonymous = [await store.save_message('session-a', 'assistant', '无轮次参数') for _ in range(2)]
    check.assertEqual(len(set(anonymous)), 2)
    passed.append('消息幂等且保留ts、上下文更新保留原text/ts、节点先写upsert及会话/轮次隔离')

    # 使用一个独立会话同时放新格式和旧格式，真实执行两路读取、转换、合并、截断。
    legacy_id = ObjectId()
    collection.rows.extend([
        {'_id': ObjectId(), 'session_id': 'mixed', 'role': 'user', 'text': '零时刻',
         'rewritten_query': '', 'item_names': [], 'ts': 0},
        {'_id': ObjectId(), 'session_id': 'mixed', 'query_id': 'old-new', 'role': 'user', 'text': '新记录1',
         'rewritten_query': '', 'item_names': [], 'ts': 1000},
        {'_id': legacy_id, 'session_id': 'mixed', 'query_id': 'legacy', 'role': 'assistant',
         'content': '旧记录2', 'created_at': datetime.fromtimestamp(2, timezone.utc), 'internal_secret': 'DO_NOT_RETURN'},
        {'_id': ObjectId(), 'session_id': 'mixed', 'query_id': 'latest', 'role': 'assistant',
         'text': '新记录3', 'content': '过时别名', 'ts': 3000, 'rewritten_query': '已改写', 'item_names': ['型号']},
    ])
    before = deepcopy(collection.rows)
    rows = await store.load_history('mixed', limit=2)
    check.assertEqual([row['text'] for row in rows], ['旧记录2', '新记录3'])
    check.assertEqual([row['ts'] for row in rows], [2000, 3000])
    check.assertEqual(rows[0]['_id'], str(legacy_id))
    for row in rows:
        check.assertTrue({'_id', 'session_id', 'role', 'text', 'ts', 'rewritten_query', 'item_names'} <= row.keys())
        check.assertEqual(row['content'], row['text'])
        check.assertIs(type(row['ts']), int)
        check.assertEqual(datetime.fromisoformat(row['created_at']).timestamp() * 1000, row['ts'])
        check.assertNotIn('internal_secret', row)
    check.assertEqual([row['ts'] for row in await store.load_history('mixed')], [0, 1000, 2000, 3000])
    check.assertEqual(collection.rows, before, '兼容读取不应悄悄迁移或改写旧文档')
    check.assertTrue(all(query.get('session_id') == 'mixed' for query in collection.reads))
    json.dumps(rows, ensure_ascii=False)
    passed.append('新旧字段混合读取、canonical文本优先、毫秒/ISO别名、最近limit正序和无隐式迁移')

    invalid_saves = [
        {'session_id': ''}, {'session_id': 's' * 129}, {'session_id': None},
        {'role': 'tool'}, {'role': None}, {'text': ''}, {'text': 10},
        {'query_id': ''}, {'query_id': 'q' * 129}, {'rewritten_query': None},
        {'item_names': '型号'}, {'item_names': [7]}, {'ts': True}, {'ts': -1}, {'ts': 1.5},
    ]
    writes_before = len(collection.writes)
    for invalid in invalid_saves:
        arguments = {'session_id': 'valid', 'role': 'user', 'text': '有效'}
        arguments.update(invalid)
        with check.assertRaises(ValueError):
            await store.save_message(**arguments)
    for limit in (True, 0, 201, 1.5, '2'):
        with check.assertRaises(ValueError):
            await store.load_history('mixed', limit=limit)
    with check.assertRaises(ValueError):
        await store.update_user_context('session-a', '', text='问题', rewritten_query='', item_names=[])
    with check.assertRaises(ValueError):
        await store.clear_session('')
    check.assertEqual(len(collection.writes), writes_before)
    passed.append('会话/轮次/角色/文本/主体列表/时间严格校验，非法入参和limit在数据库操作前拒绝')

    await store.append_user('round', 'q1', 'PRIVATE_TOOL_TEXT_本轮问题')
    await store.complete_turn('round', 'q1', {'rewritten_query': '本轮改写', 'item_names': ['网关']},
                             {'status': 'completed', 'answer': 'PRIVATE_TOOL_TEXT_本轮回答',
                              'citations': [{'evidence_id': 'proof'}], 'images': []})
    round_rows = [row for row in collection.rows if row['session_id'] == 'round']
    check.assertEqual({row['role'] for row in round_rows}, {'user', 'assistant'})
    for row in round_rows:
        check.assertEqual(row['rewritten_query'], '本轮改写')
        check.assertEqual(row['item_names'], ['网关'])
        check.assertIs(type(row['ts']), int)
        check.assertNotIn('content', row)
    await store.complete_turn('round', 'q1', {'rewritten_query': '本轮改写', 'item_names': ['网关']},
                             {'status': 'completed', 'answer': 'PRIVATE_TOOL_TEXT_本轮回答'})
    check.assertEqual(len([row for row in collection.rows if row['session_id'] == 'round']), 2)
    await store.append_user('round', 'stub', '占位问题')
    await store.complete_turn('round', 'stub', {}, {'status': 'stub', 'answer': '不能保存的占位回答'})
    check.assertFalse(any(row['session_id'] == 'round' and row['query_id'] == 'stub' and row['role'] == 'assistant'
                         for row in collection.rows))
    count = await store.clear_session('round')
    check.assertEqual(count, 3)
    check.assertFalse(any(row['session_id'] == 'round' for row in collection.rows))
    check.assertTrue(any(row['session_id'] == 'mixed' for row in collection.rows))
    passed.append('旧Web入口复用新schema、完成轮次更新元数据且不重复、占位不伪造助手及定向删除')

    expected_ids = {}
    for role, timestamp in [('system', 30000), ('user', 10000), ('assistant', 20000)]:
        expected_ids[role] = await store.save_message('langchain', role, 'PRIVATE_TOOL_TEXT_' + role,
            query_id='message-' + role, rewritten_query='PRIVATE_TOOL_TEXT_改写-' + role,
            item_names=['网关'], ts=timestamp)
    assistant_row = next(row for row in collection.rows if row['session_id'] == 'langchain' and row['role'] == 'assistant')
    assistant_row.update(citations=[{'evidence_id': 'source-1'}], images=['https://example.invalid/image.png'], status='completed')
    assistant_row['internal_secret'] = 'PRIVATE_TOOL_SECRET_not_metadata'
    stored_before = deepcopy(collection.rows)
    messages = await store.load_messages('langchain')
    check.assertEqual([type(message) for message in messages], [HumanMessage, AIMessage, SystemMessage])
    for message, role, timestamp in zip(messages, ['user', 'assistant', 'system'], [10000, 20000, 30000]):
        check.assertIsInstance(message, BaseMessage)
        check.assertEqual(message.content, 'PRIVATE_TOOL_TEXT_' + role)
        check.assertEqual(message.id, expected_ids[role])
        check.assertEqual(message.additional_kwargs['session_id'], 'langchain')
        check.assertEqual(message.additional_kwargs['query_id'], 'message-' + role)
        check.assertEqual(message.additional_kwargs['rewritten_query'], 'PRIVATE_TOOL_TEXT_改写-' + role)
        check.assertEqual(message.additional_kwargs['item_names'], ['网关'])
        check.assertEqual(message.additional_kwargs['ts'], timestamp)
        check.assertNotIn('internal_secret', message.additional_kwargs)
    check.assertEqual(messages[1].additional_kwargs['citations'], [{'evidence_id': 'source-1'}])
    check.assertEqual(messages[1].additional_kwargs['images'], ['https://example.invalid/image.png'])
    check.assertEqual(messages[1].additional_kwargs['status'], 'completed')
    check.assertEqual([type(message) for message in await store.load_messages('langchain', limit=2)], [AIMessage, SystemMessage])
    check.assertEqual(await store.load_messages('no-messages'), [])
    dictionary_rows = await store.load_history('langchain')
    check.assertTrue(all(isinstance(row, dict) for row in dictionary_rows), '原字典读取协议必须保留')
    messages[0].content = '调用方修改内容'
    messages[0].additional_kwargs['item_names'].append('调用方修改主体')
    messages[1].additional_kwargs['citations'][0]['evidence_id'] = 'modified'
    check.assertEqual(collection.rows, stored_before)
    check.assertEqual((await store.load_messages('langchain'))[1].additional_kwargs['citations'][0]['evidence_id'], 'source-1')
    # 即使上游复用同一个字典列表，转换后的嵌套metadata也必须独立。
    dictionary_before = deepcopy(dictionary_rows)
    async def cached_history(session_id, limit=50):
        return dictionary_rows
    with patch.object(store, 'load_history', new=cached_history):
        copied_messages = await store.load_messages('langchain')
        copied_messages[0].additional_kwargs['item_names'].append('临时变更')
        copied_messages[1].additional_kwargs['citations'][0]['evidence_id'] = 'temporary'
    check.assertEqual(dictionary_rows, dictionary_before)
    collection.rows.append({'_id': ObjectId(), 'session_id': 'unknown-role', 'role': 'PRIVATE_TOOL_SECRET_ROLE',
        'text': 'PRIVATE_TOOL_TEXT_未知角色消息', 'ts': 40000, 'rewritten_query': '', 'item_names': []})
    with check.assertRaises(ValueError) as error:
        await store.load_messages('unknown-role')
    check.assertNotIn('PRIVATE_TOOL_SECRET_ROLE', str(error.exception))
    passed.append('LangChain三角色对象、内容ID和metadata、时间排序limit、空历史、深拷贝与未知角色安全失败')

    await store.close()
    await store.close()
    check.assertEqual(client.closed, 1)
    calls = factory.call_count
    with check.assertRaises(HistoryUnavailable):
        await store.load_history('mixed')
    check.assertEqual(factory.call_count, calls)
    unconfigured = MongoHistoryStore(uri='')
    with check.assertRaises(HistoryUnavailable):
        await unconfigured.save_message('s', 'user', '问题')
    await unconfigured.close()
    passed.append('关闭幂等、关闭后不重连、未配置存储明确拒绝写入')


def run_checks():
    passed = []
    with TemporaryDirectory() as directory, ExitStack() as cleanup:
        cleanup.callback(logging.shutdown)
        path = configure_logging(Path(directory))
        client = Client()
        network = cleanup.enter_context(patch('socket.create_connection', side_effect=AssertionError('network forbidden')))
        requests = cleanup.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('network forbidden')))
        factory = cleanup.enter_context(patch('pymongo.MongoClient', return_value=client))
        asyncio.run(verify_tools(passed, client, factory))
        text = path.read_text(encoding='utf-8')
        check.assertNotIn('PRIVATE_TOOL_TEXT', text)
        check.assertNotIn('PRIVATE_TOOL_SECRET', text)
        network.assert_not_called()
        requests.assert_not_called()
        passed.append('生命周期和校验日志无正文/凭据，全部数据库与网络操作被替身隔离')
    for message in passed:
        print('PASS:', message)
    print('PASS groups:', len(passed))


if __name__ == '__main__':
    run_checks()
