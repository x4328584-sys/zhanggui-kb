"""共享检索状态验证：真实 LangGraph 并行合并，不请求外部服务。"""

from copy import deepcopy
from pathlib import Path
import sys
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.graph import END, START, StateGraph
from state import ImportGraphState, RetrievalGraphState, WorkflowState, merge_retrieval_results

check = TestCase()
check.assertIs(RetrievalGraphState, WorkflowState)
check.assertIs(ImportGraphState, WorkflowState)

def hit(pk):
    return {'evidence_id': f'milvus:test_chunks:{pk}', 'source_type': 'milvus',
            'pk': pk, 'file_title': '说明书', 'item_name': '网关', 'content': '测试切片',
            'collection_name': 'test_chunks', 'score': 0.8, 'score_type': 'IP',
            'metadata': {'source': ['fixture']}}

def branch(question, pk):
    return {'query': question, 'chunks': [hit(pk)], 'status': 'complete'}

initial = WorkflowState(task_id='retrieval-test-1', session_id='session-test',
    original_question='它怎么连接？', chat_history=[{'role':'user','content':'请介绍这款网关。'}],
    retrieval_status='pending', retrieval_results={})
before = deepcopy(initial)

def rewrite(state):
    return {'rewritten_question':'网关如何连接？', 'retrieval_status':'running'}

def original_search(state):
    return {'retrieval_results': {'original_dense':branch(state['original_question'], 101)}}

def rewritten_search(state):
    return {'retrieval_results': {'rewritten_sparse':branch(state['rewritten_question'], 102)}}

def collect(state):
    check.assertEqual(set(state['retrieval_results']), {'original_dense','rewritten_sparse'})
    return {'retrieved_chunks': [deepcopy(result['chunks'][0])
                                for result in state['retrieval_results'].values()],
            'retrieval_status':'complete'}

builder=StateGraph(RetrievalGraphState)
for name, node in [('rewrite',rewrite),('original_search',original_search),
                   ('rewritten_search',rewritten_search),('collect',collect)]:
    builder.add_node(name,node)
builder.add_edge(START,'rewrite')
builder.add_edge('rewrite','original_search')
builder.add_edge('rewrite','rewritten_search')
builder.add_edge(['original_search','rewritten_search'],'collect')
builder.add_edge('collect',END)
graph=builder.compile()
result=graph.invoke(initial)
check.assertEqual(initial,before)
check.assertEqual(result['original_question'],initial['original_question'])
check.assertEqual(result['rewritten_question'],'网关如何连接？')
check.assertEqual(result['chat_history'],initial['chat_history'])
check.assertEqual({c['pk'] for c in result['retrieved_chunks']},{101,102})
check.assertEqual(result['retrieval_status'],'complete')
print('PASS: 同一状态类型、真实LangGraph并行分支合并、原问题与历史保留、局部更新')

left={'original_dense':branch('原问题',101)}
right={'rewritten_sparse':branch('改写问题',102)}
left_before,right_before=deepcopy(left),deepcopy(right)
merged=merge_retrieval_results(left,right)
check.assertEqual(merged,merge_retrieval_results(right,left))
merged['original_dense']['chunks'][0]['metadata']['source'].append('changed')
merged['rewritten_sparse']['chunks'][0]['content']='changed'
check.assertEqual(left,left_before)
check.assertEqual(right,right_before)
check.assertEqual(merge_retrieval_results(left,left),left)
replacement={'original_dense':{'query':'新问题','chunks':[],'status':'complete'}}
updated=merge_retrieval_results({**left,**right},replacement)
check.assertEqual(updated['original_dense']['chunks'],[])
check.assertEqual(updated['rewritten_sparse'],right['rewritten_sparse'])
print('PASS: 深层输入隔离、不同方向合并、重复更新不累加、零命中替换旧结果')

for bad in [None, [], {' ':branch('query',1)}, {'x':{}},
            {'x':{'query':'query','chunks':[None],'status':'complete'}},
            {'x':{'query':'query','chunks':[hit(1)],'status':'failed'}}]:
    with check.assertRaises(ValueError):merge_retrieval_results({},bad)
failed={'query':'query','chunks':[],'status':'failed','error_code':'RETRIEVAL_TIMEOUT'}
check.assertEqual(merge_retrieval_results({}, {'x':failed})['x'],failed)
second=graph.invoke(WorkflowState(task_id='retrieval-test-2',original_question='第二个问题',chat_history=[]))
check.assertEqual(second['chat_history'],[])
check.assertEqual(second['retrieval_results']['original_dense']['query'],'第二个问题')
check.assertEqual(initial,before)
print('PASS: 非法更新拒绝、失败与零命中分开、请求之间状态隔离')
