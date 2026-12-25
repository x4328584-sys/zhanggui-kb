"""直接运行时，按用户三条示例实测远程历史；仅清理独立测试会话。"""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kb.history import MongoHistoryStore
from langchain_core.messages import AIMessage, HumanMessage
from workflow_logging import configure_logging, log_async_step, logger


@log_async_step
async def run_example_check() -> dict:
    """验证写入、按时间读取、limit、商品字段及返回类型，不涉及真实模型。"""
    sid = '000015_hybrid_' + uuid4().hex
    store = MongoHistoryStore()
    if not store.configured:
        raise RuntimeError('MongoDB 尚未配置')
    sample = [
        {'role': 'user', 'text': '你好 (Hybrid)', 'item_names': [], 'ts': 1000},
        {'role': 'assistant', 'text': '你好！我是基于原生 Mongo + LangChain 对象的助手。',
         'item_names': [], 'ts': 1001},
        {'role': 'user', 'text': '这个万用表怎么换电池？', 'item_names': ['混合万用表'], 'ts': 1002},
    ]
    # assistant 文本为用户给出的固定测试数据，不调用模型。
    try:
        logger.info('[history_example] 开始 | 会话=%s | 计划写入=3 | 集合=%s', sid, store._collection_name)
        # 故意乱序写入，确保读取顺序由 ts 决定，而非插入先后。
        ids = []
        for index in (2, 0, 1):
            record = sample[index]
            ids.append(await store.save_message(sid, record['role'], record['text'],
                item_names=record['item_names'], ts=record['ts']))
        assert len(set(ids)) == 3, '三次新增应返回不同的 Mongo 标识'
        records = await store.load_history(sid, limit=5)
        assert len(records) == 3, '最近五条应返回当前会话实际存在的三条'
        for saved, expected in zip(records, sample):
            assert isinstance(saved, dict), '当前公开协议应是字典记录'
            assert saved['session_id'] == sid
            assert {'_id', 'session_id', 'role', 'text', 'rewritten_query', 'item_names', 'ts'} <= saved.keys()
            for key in ('role', 'text', 'item_names', 'ts'):
                assert saved[key] == expected[key], '消息字段回读应与写入一致'
            assert isinstance(saved['ts'], int) and not isinstance(saved['ts'], bool)
            assert saved['rewritten_query'] == ''
        recent_two = await store.load_history(sid, limit=2)
        assert [record['ts'] for record in recent_two] == [1001, 1002], '取最近两条后仍按时间升序返回'
        messages = await store.load_messages(sid, limit=5)
        assert len(messages) == 3
        assert [type(message) for message in messages] == [HumanMessage, AIMessage, HumanMessage]
        for message, record in zip(messages, records):
            assert message.content == record['text'] and message.id == record['_id']
            for key in ('session_id', 'query_id', 'rewritten_query', 'item_names', 'ts'):
                assert message.additional_kwargs[key] == record[key]
        assert messages[2].additional_kwargs['item_names'] == ['混合万用表']
        assert [message.additional_kwargs['ts'] for message in await store.load_messages(sid, limit=2)] == [1001, 1002]
        # 切换到一个全新的连接，确保查询来自 MongoDB，而非实例内缓存。
        reader = MongoHistoryStore()
        try:
            assert await reader.load_history(sid, limit=5) == records
            assert await reader.load_history('no_match_' + uuid4().hex, limit=5) == []
        finally:
            await reader.close()
        result = {'count': len(records), 'roles': [record['role'] for record in records],
                  'timestamps': [record['ts'] for record in records],
                  'item_names_preserved': records[2]['item_names'] == ['混合万用表'],
                  'return_type': 'HumanMessage/AIMessage/HumanMessage', 'limit_and_order': True,
                  'fresh_connection': True}
        logger.info('[history_example] 验证通过 | 条数=%d | 字典与LangChain消息=通过 | 排序/limit/主体字段/新连接=通过', len(records))
        return result
    finally:
        try:
            count = await store.clear_session(sid)
            assert await store.load_history(sid, limit=5) == []
            logger.info('[history_example] 清理完成 | 仅本次测试会话 | 删除条数=%d', count)
        finally:
            await store.close()


if __name__ == '__main__':
    configure_logging(ROOT / 'outputs' / 'history_example_check')
    try:
        result = asyncio.run(run_example_check())
        print('PASS: 查询到的记录数:', result['count'])
        for index, (role, stamp) in enumerate(zip(result['roles'], result['timestamps']), start=1):
            print(f'  #{index} role={role} ts={stamp}')
        print('PASS: item_names 保存正确；最近 N 条、时间排序、独立会话及新连接回读正确')
        print('PASS: LangChain 对象 HumanMessage -> AIMessage -> HumanMessage，content/id/metadata 完整')
        print('COMPATIBILITY: load_history 继续返回字典记录，Web 接口兼容')
        print('CLEANUP: 本次独立测试会话已清理，既有会话未修改')
    except Exception as error:
        # 不将连接异常中的 URI、凭据或服务端正文输出到终端。
        print('FAIL:', type(error).__name__, '(details omitted)')
        raise SystemExit(1) from None
