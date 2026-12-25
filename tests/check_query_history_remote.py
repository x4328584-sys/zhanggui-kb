"""Explicit remote MongoDB HTTP history test; deletes only its own random test session."""
from copy import deepcopy
from pathlib import Path
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from fastapi.testclient import TestClient
from kb.history import MongoHistoryStore
from kb.query_process.node_item_name_confirm import persist_confirmation_history
from kb.web.file_import_service import create_app, WebConfig


class TrackingStore(MongoHistoryStore):
    """Count node/completion updates without retaining or printing message content."""
    def __init__(self):
        super().__init__()
        self.context_updates = []

    async def update_user_context(self, session_id, query_id, *, text, rewritten_query, item_names):
        self.context_updates.append((session_id, query_id))
        await super().update_user_context(session_id, query_id, text=text,
            rewritten_query=rewritten_query, item_names=item_names)


async def read_raw_session(store, session_id):
    """Read only the random test session; never print raw documents."""
    return await store._run_blocking(lambda: list(store._get_collection().find({'session_id':session_id})))


def assert_raw_six_fields(records):
    expected = {'session_id','role','text','rewritten_query','item_names','ts','query_id','_id'}
    for record in records:
        assert expected <= record.keys()
        # BSON stores millisecond values as Int64, which is a Python int subclass.
        assert isinstance(record['ts'], int) and not isinstance(record['ts'], bool) and record['ts'] > 0
        assert isinstance(record['text'], str) and isinstance(record['rewritten_query'], str)
        assert isinstance(record['item_names'], list)
        assert 'content' not in record and 'created_at' not in record


async def fixture_runner(state, emit, *, stream):
    """This is explicit interface fixture text, not a model-generated answer."""
    await emit('progress',{'node':'interface_check','status':'done'})
    if stream:
        await emit('delta',{'text':'接口持久化验证文本'})
    return {'status':'completed','answer':'接口持久化验证文本（非模型答案）',
            'citations':[],'images':[],
            '_history':{'rewritten_query':'接口验证的改写问题','item_names':['测试主体']}}


def run_checks():
    sid=str(uuid4())
    graph_sid=str(uuid4())
    config=WebConfig(output_dir=ROOT/'outputs'/'query_history_remote_check')
    first=create_app(config=config,query_runner=fixture_runner,query_execution_mode='stub')
    if not first.state.query_service.history_store.configured:
        raise RuntimeError('Remote MongoDB is not configured')
    if first.state.query_service.history_store._collection_name != 'kb002':
        raise RuntimeError('Remote test requires the configured kb002 collection')
    try:
        with TestClient(first) as client:
            response=client.post('/query',json={'query':'接口验证问题','session_id':sid,'is_stream':False})
            assert response.status_code==200
            result=response.json()
            assert result['history_persisted'] and result['status']=='completed'
            assert '_history' not in result and result['done_list']==['interface_check']
            history=client.get('/history/'+sid).json()['items']
            assert [item['role'] for item in history]==['user','assistant']
            assert all(item['rewritten_query']=='接口验证的改写问题' for item in history)
            assert all(item['item_names']==['测试主体'] for item in history)
            assert all(len(item['_id'])==24 for item in history)
            assert all(type(item['ts']) is int for item in history)
            raw = client.portal.call(read_raw_session, first.state.query_service.history_store, sid)
            assert len(raw) == 2
            assert_raw_six_fields(raw)
            saved=deepcopy(history)
        # A fresh application/client proves records are not coming from service memory.
        second=create_app(config=config,query_runner=fixture_runner,query_execution_mode='stub')
        with TestClient(second) as client:
            assert client.get('/health').json()=={'ok':True}
            assert client.get('/chat.html').status_code==200
            assert client.get('/history/'+sid).json()['items']==saved
            assert len(client.get('/history/'+sid+'?limit=1').json()['items'])==1
            deleted=client.delete('/history/'+sid)
            assert deleted.status_code==200
            assert deleted.json()['deleted_count']==2
            assert deleted.json()['message']=='History cleared'
            assert client.get('/history/'+sid).json()['items']==[]
        print('PASS: real remote MongoDB HTTP submit/history, user+assistant metadata, durable restore after client restart, limit, session-only deletion')
        # Exercise the actual default stub graph and its Runtime-injected history store.
        tracking = TrackingStore()
        assert tracking._collection_name == 'kb002'
        graph_app = create_app(config=config, query_history_store=tracking, query_execution_mode='stub')
        with TestClient(graph_app) as client:
            original = '默认查询图的六字段历史链路验证'
            response = client.post('/query', json={'query':original,'session_id':graph_sid,'is_stream':False})
            assert response.status_code == 200
            result = response.json()
            assert result['status'] == 'stub' and result['history_persisted'] is True
            assert '_history' not in result and len(result['done_list']) == 8
            query_id = result['query_id']
            assert tracking.context_updates == [(graph_sid,query_id),(graph_sid,query_id)]
            raw = client.portal.call(read_raw_session, tracking, graph_sid)
            assert len(raw) == 1 and raw[0]['role'] == 'user'
            assert_raw_six_fields(raw)
            before = deepcopy(raw[0])
            assert before['text'] == original and before['rewritten_query'] == original
            assert before['item_names'] == []
            # Explicit fixture values test persistence semantics, not LLM recognition accuracy.
            state = {'session_id':graph_sid,'task_id':query_id,
                     'original_question':'重试输入不得替换已保存的原始问题'}
            updates = {'rewritten_question':'历史回填验证的独立改写问题',
                       'confirmed_entities':[{'name':'测试主体A'},{'name':'测试主体A'},{'name':'测试主体B'}]}
            assert client.portal.call(persist_confirmation_history, state, updates, tracking) is True
            assert client.portal.call(persist_confirmation_history, state, updates, tracking) is True
            after = client.portal.call(read_raw_session, tracking, graph_sid)
            assert len(after) == 1 and after[0]['role'] == 'user'
            assert_raw_six_fields(after)
            assert after[0]['_id'] == before['_id']
            assert after[0]['text'] == before['text'] and after[0]['ts'] == before['ts']
            assert after[0]['rewritten_query'] == updates['rewritten_question']
            assert after[0]['item_names'] == ['测试主体A','测试主体B']
            visible = client.get('/history/'+graph_sid).json()['items']
            assert len(visible) == 1 and visible[0]['role'] == 'user'
            assert visible[0]['ts'] == before['ts']
            assert client.delete('/history/'+graph_sid).json()['deleted_count'] == 1
            assert client.get('/history/'+graph_sid).json()['items'] == []
        print('PASS: actual default Web-to-graph-to-kb002 chain, two context updates, one canonical user row, no stub assistant, same-turn fixture retry preserves original text/ts')
        print('NOTE: completed answers and rewritten/entity values are explicit test fixtures; the default graph remains stub and performs no real LLM recognition')
        print('PASS groups: 2')
    finally:
        import asyncio
        async def cleanup():
            store=MongoHistoryStore(collection='kb002')
            try:
                for test_session in (sid,graph_sid):
                    await store.clear_session(test_session)
            finally:
                await store.close()
        asyncio.run(cleanup())


if __name__=='__main__':
    try:
        run_checks()
    except Exception as error:
        print('FAIL:',type(error).__name__,'(details omitted)')
        raise SystemExit(1)
