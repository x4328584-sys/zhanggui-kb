"""流程图对应的状态契约测试；节点均为固定数据桩，不实现检索算法。"""

from copy import deepcopy
from pathlib import Path
import sys
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.graph import START, END, StateGraph
from state import RetrievalGraphState, RetrievedChunk, SplitStats, merge_retrieval_results

check = TestCase()
directions = ['question_vector', 'hyde_vector', 'web_search', 'knowledge_graph']
plan = {'enabled_directions':directions, 'branch_top_k':10, 'rrf_k':60, 'rrf_top_k':10,
        'rerank_max_top_k':5, 'max_clarification_rounds':2, 'context_max_chars':6000}
check.assertTrue({'oversized_chunks', 'short_chunks'} <= SplitStats.__required_keys__)
check.assertTrue({'evidence_id','source_type','file_title','content'} <= RetrievedChunk.__required_keys__)
check.assertTrue({'pk','item_name'} <= RetrievedChunk.__optional_keys__)

milvus = {'evidence_id':'milvus:chunks:9', 'source_type':'milvus', 'pk':9,
          'collection_name':'chunks', 'file_title':'说明书', 'content':'PRIVATE_EVIDENCE',
          'score':0.8, 'score_type':'IP', 'import_version':'version-1'}
web = {'evidence_id':'web:fixture-hash', 'source_type':'web', 'file_title':'厂商说明',
       'content':'PRIVATE_WEB', 'source_url':'https://example.test/manual', 'score':5.2,
       'score_type':'provider_score'}
kg = {'evidence_id':'graph:fixture-fact', 'source_type':'knowledge_graph', 'file_title':'设备关系',
      'content':'PRIVATE_GRAPH', 'graph_entity_ids':['entity-1','entity-2']}
calls=[]

def prepare(state):
    if state['original_question']=='不明确':
        return {'intent_status':'needs_clarification', 'clarification_question':'请确认设备型号。',
                'clarification_round':state.get('clarification_round',0)+1,
                'retrieval_status':'needs_clarification', 'answer_status':'needs_clarification'}
    return {'intent_status':'clear','intent_summary':'设备配置查询','rewritten_question':'PRIVATE_REWRITE',
            'entity_candidates':[{'entity_id':'entity-1','name':'网关','source':'user'}],
            'confirmed_entities':[{'entity_id':'entity-1','name':'网关','source':'user'}],
            'retrieval_status':'running'}

def branch_stub(direction):
    def run(state):
        calls.append(direction)
        if direction not in state['retrieval_plan']['enabled_directions']:
            return {'retrieval_results': {direction:{'query':state['rewritten_question'],
                'chunks':[],'status':'skipped','error_code':'DIRECTION_DISABLED'}}}
        evidence = deepcopy(web if direction=='web_search' else kg if direction=='knowledge_graph' else milvus)
        update = {'retrieval_results':{direction:{'query':state['rewritten_question'],
            'chunks':[evidence], 'status':'complete','elapsed_seconds':0.01}}}
        if direction=='question_vector':
            update.update(query_dense_vector=[1.0,0.0],query_sparse_vector={3:0.7})
        elif direction=='hyde_vector':
            update.update(hypothetical_answer='PRIVATE_HYPOTHESIS',hyde_dense_vector=[0.0,1.0],
                          hyde_sparse_vector={8:0.6})
            update['retrieval_results'][direction]['query']='PRIVATE_HYPOTHESIS'
        return update
    return run

def fusion_stub(state):
    # 仅构造预期固定输出，验证阶段字段传递；这里没有实现RRF或去重算法。
    check.assertEqual(set(state['retrieval_results']),set(directions))
    candidate = deepcopy(milvus)
    candidate.update(rrf_score=0.03,source_ranks={'question_vector':1,'hyde_vector':1},
                     source_scores={'question_vector':0.8,'hyde_vector':0.8},
                     retrieval_directions=['question_vector','hyde_vector'])
    return {'retrieved_chunks':[candidate,deepcopy(kg)],'retrieval_status':'complete'}

def rerank_stub(state):
    candidate = deepcopy(state['retrieved_chunks'][0])
    candidate['rerank_score']=0.9
    return {'reranked_chunks':[candidate],'context_chunks':[deepcopy(candidate)]}

def answer_stub(state):
    c=state['context_chunks'][0]
    return {'answer':'测试回答','answer_status':'generated','answer_citations':[
        {'evidence_id':c['evidence_id'],'file_title':c['file_title'],'source_type':c['source_type']} ]}

builder=StateGraph(RetrievalGraphState)
builder.add_node('prepare',prepare)
for direction in directions:builder.add_node(direction,branch_stub(direction))
for name,node in [('fusion',fusion_stub),('rerank',rerank_stub),('answer',answer_stub)]:builder.add_node(name,node)
builder.add_edge(START,'prepare')
builder.add_conditional_edges('prepare',lambda s: END if s['intent_status']=='needs_clarification' else directions,
                              {END:END,**{d:d for d in directions}})
builder.add_edge(directions,'fusion')
builder.add_edge('fusion','rerank');builder.add_edge('rerank','answer');builder.add_edge('answer',END)
graph=builder.compile()
initial=RetrievalGraphState(task_id='query-001',original_question='PRIVATE_QUESTION',
    chat_history=[{'role':'user','content':'PRIVATE_HISTORY'}],retrieval_plan=deepcopy(plan))
before=deepcopy(initial)
with check.assertLogs('zhanggui',level='DEBUG') as logs:
    result=graph.invoke(initial)
check.assertEqual(initial,before)
check.assertEqual(set(calls),set(directions))
check.assertEqual(result['original_question'],'PRIVATE_QUESTION')
check.assertEqual(result['confirmed_entities'][0]['entity_id'],'entity-1')
check.assertNotEqual(result['query_dense_vector'],result['hyde_dense_vector'])
check.assertEqual(result['retrieved_chunks'][0]['score'],0.8)
check.assertNotIn('rerank_score',result['retrieved_chunks'][0])
check.assertEqual(result['reranked_chunks'][0]['rrf_score'],0.03)
check.assertEqual(result['reranked_chunks'][0]['rerank_score'],0.9)
check.assertEqual(result['answer_citations'][0]['evidence_id'],result['context_chunks'][0]['evidence_id'])
check.assertNotIn('pk',result['retrieval_results']['web_search']['chunks'][0])
check.assertNotIn('pk',result['retrieval_results']['knowledge_graph']['chunks'][0])
for secret in ['PRIVATE_QUESTION','PRIVATE_HISTORY','PRIVATE_REWRITE','PRIVATE_HYPOTHESIS',
               'PRIVATE_EVIDENCE','PRIVATE_WEB','PRIVATE_GRAPH']:
    check.assertNotIn(secret,'\n'.join(logs.output))
print('PASS: 四路并行状态、网页/图谱无需伪造pk、双查询向量隔离、三阶段分数与引用字段、日志脱敏')

calls.clear()
clarified=graph.invoke(RetrievalGraphState(task_id='query-002',original_question='不明确',
    chat_history=[],retrieval_plan=deepcopy(plan),clarification_round=0))
check.assertEqual(calls,[])
check.assertEqual(clarified['clarification_round'],1)
check.assertEqual(clarified['answer_status'],'needs_clarification')
check.assertNotIn('answer',clarified)
check.assertNotIn('hypothetical_answer',clarified)
check.assertEqual(clarified['retrieval_results'],{})
print('PASS: 澄清分支可提前结束、没有触发召回/生成、不同请求状态隔离')

limited=deepcopy(initial)
limited['retrieval_plan']['enabled_directions']=['question_vector','hyde_vector']
result=graph.invoke(limited)
for direction in ['web_search','knowledge_graph']:
    check.assertEqual(result['retrieval_results'][direction]['status'],'skipped')
    check.assertEqual(result['retrieval_results'][direction]['chunks'],[])
check.assertEqual(result['answer_status'],'generated')
print('PASS: 未启用方向显式跳过，结果状态保留；图内节点仅测试桩，无真实服务调用')
