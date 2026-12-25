"""确认节点历史集成：真实 LangGraph + 显式存储替身，无业务外连。"""
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.runtime import Runtime
from kb.history import HistoryUnavailable
from kb.query_process.context import QueryContext
from kb.query_process.node_item_name_confirm import node_item_name_confirm, persist_confirmation_history
from kb.web.query_runner import run_query_graph

check = TestCase()


class StoreSpy:
    configured = True

    def __init__(self):
        self.calls = []
        self.fail = False

    async def update_user_context(self, session_id, query_id, **values):
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError('PRIVATE_DATABASE_URI_AND_PASSWORD')
        self.calls.append((session_id, query_id, deepcopy(values)))


def initial(sid='session-a', task='task-a'):
    return {'session_id':sid, 'task_id':task, 'original_question':'PRIVATE_ORIGINAL',
            'chat_history':[{'role':'user','content':'PRIVATE_PREVIOUS'}],
            'query_execution_mode':'stub'}


async def checks():
    state = initial()
    before = deepcopy(state)
    with patch('socket.create_connection', side_effect=AssertionError('No external network')) as network:
        with check.assertLogs('zhanggui', level='INFO') as logs:
            skipped = await node_item_name_confirm(state)
            skipped2 = await node_item_name_confirm(state, Runtime(context=QueryContext()))
        check.assertFalse(skipped['history_user_saved'])
        check.assertFalse(skipped2['history_user_saved'])
        check.assertEqual(state,before)
        check.assertNotIn('PRIVATE_', '\n'.join(logs.output))
        print('PASS: 无运行依赖时明确跳过保存、状态不变、正文不进日志')

        store=StoreSpy()
        updates=await node_item_name_confirm(state,Runtime(context=QueryContext(history_store=store)))
        check.assertTrue(updates['history_user_saved'])
        check.assertEqual(store.calls,[('session-a','task-a',{
            'text':'PRIVATE_ORIGINAL','rewritten_query':'PRIVATE_ORIGINAL','item_names':[]})])
        check.assertNotIn('history_store',updates)
        check.assertEqual(state,before)
        print('PASS: 节点保存原问题与改写字段、复用原任务ID、客户端不进共享状态')

        rich = {'rewritten_question':'PRIVATE_REWRITE', 'confirmed_entities':[
            {'name':'网关','entity_id':'1','source':'user'},
            {'name':'网关','entity_id':'2','source':'milvus'},
            {'name':'电表','entity_id':'3','source':'user'}]}
        rich_before=deepcopy(rich)
        await persist_confirmation_history(state,rich,store)
        check.assertEqual(store.calls[-1][2]['item_names'],['网关','电表'])
        check.assertEqual(store.calls[-1][2]['text'],'PRIVATE_ORIGINAL')
        check.assertEqual(store.calls[-1][2]['rewritten_query'],'PRIVATE_REWRITE')
        check.assertEqual(rich,rich_before)
        with check.assertRaises(ValueError):
            await persist_confirmation_history({'original_question':'x'},rich,store)
        print('PASS: 识别元数据映射与主体去重、缺少会话或轮次时拒绝保存')

        store.fail=True
        with check.assertLogs('zhanggui',level='ERROR') as errors:
            with check.assertRaises(HistoryUnavailable):
                await node_item_name_confirm(state,Runtime(context=QueryContext(history_store=store)))
        check.assertNotIn('PRIVATE_', '\n'.join(errors.output))
        print('PASS: 数据库失败向上返回安全错误、不返回保存成功、不泄露凭据或正文')

        store_a,store_b=StoreSpy(),StoreSpy()
        events_a,events_b=[],[]
        async def emit_a(name,data): events_a.append((name,data))
        async def emit_b(name,data): events_b.append((name,data))
        result_a,result_b=await asyncio.gather(
            run_query_graph(initial('a','one'),emit_a,history_store=store_a),
            run_query_graph(initial('b','two'),emit_b,history_store=store_b))
        check.assertEqual(len(store_a.calls),1)
        check.assertEqual(len(store_b.calls),1)
        check.assertEqual(store_a.calls[0][:2],('a','one'))
        check.assertEqual(store_b.calls[0][:2],('b','two'))
        check.assertEqual(len(events_a),16)
        check.assertEqual(len(events_b),16)
        check.assertEqual(result_a['status'],'stub')
        check.assertEqual(result_b['status'],'stub')
        check.assertNotIn('history_store',str(events_a)+str(events_b)+str(result_a))
        network.assert_not_called()
        print('PASS: 真实主图Runtime注入、并发会话依赖隔离、16个进度事件与存档执行')
    print('PASS groups: 5')


if __name__=='__main__':
    asyncio.run(checks())
