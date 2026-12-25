"""只独立调用节点骨架，不构建查询主图，不执行端到端业务流程。"""

from copy import deepcopy
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.query_process import nodes
from state import WorkflowState

check = TestCase()
functions = [
    nodes.node_load_history, nodes.node_confirm_subject, nodes.node_clarify,
    nodes.node_rewrite_query, nodes.node_question_vector, nodes.node_generate_hypothetical,
    nodes.node_hyde_vector, nodes.node_web_search, nodes.node_align_entities,
    nodes.node_knowledge_graph, nodes.node_rrf_fusion, nodes.node_rerank,
    nodes.node_build_context, nodes.node_generate_answer,
]
directions=['question_vector','hyde_vector','web_search','knowledge_graph']
state = WorkflowState(original_question='PRIVATE_QUESTION',rewritten_question='PRIVATE_REWRITE',
    chat_history=[{'role':'user','content':'PRIVATE_HISTORY'}],clarification_round=1,
    confirmed_entities=[{'entity_id':'entity-1','name':'PRIVATE_ENTITY','source':'user'}],
    retrieved_chunks=[{'evidence_id':'test:1','source_type':'web','file_title':'test',
                       'content':'PRIVATE_CONTENT'}],
    retrieval_plan={'enabled_directions':directions})
before=deepcopy(state)
outputs={}
with patch('socket.create_connection',side_effect=AssertionError('Network forbidden')) as network:
    with check.assertLogs('zhanggui',level='DEBUG') as logs:
        for function in functions:
            outputs[function.__name__]=function(state)
            check.assertEqual(state,before)
            check.assertEqual(outputs[function.__name__]['query_node_trace'],[function.__name__.removeprefix('node_')])
    network.assert_not_called()
check.assertEqual(len(outputs),14)
check.assertEqual(outputs['node_confirm_subject']['intent_status'],'pending')
check.assertEqual(outputs['node_clarify'],{'clarification_question':'','query_node_trace':['clarify']})
check.assertEqual(outputs['node_rewrite_query']['rewritten_question'],state['original_question'])
check.assertEqual(outputs['node_generate_hypothetical']['hypothetical_answer'],'')
for name,field in [('node_rrf_fusion','retrieved_chunks'),('node_rerank','reranked_chunks'),
                   ('node_build_context','context_chunks')]:
    check.assertEqual(outputs[name][field],[])
answer=outputs['node_generate_answer']
check.assertEqual(answer['answer'],'')
check.assertEqual(answer['answer_status'],'stub')
check.assertEqual(answer['answer_citations'],[])
check.assertEqual(answer['query_execution_mode'],'stub')
print('PASS: 14个骨架独立调用、局部更新、输入不变、无网络、无虚构改写/实体/证据/回答')

for name,direction in [('node_question_vector','question_vector'),('node_hyde_vector','hyde_vector'),
                       ('node_web_search','web_search'),('node_knowledge_graph','knowledge_graph')]:
    result=outputs[name]['retrieval_results']
    check.assertEqual(set(result),{direction})
    check.assertEqual(result[direction]['status'],'skipped')
    check.assertEqual(result[direction]['error_code'],'STUB_NOT_IMPLEMENTED')
    check.assertEqual(result[direction]['chunks'],[])
    disabled=deepcopy(state)
    disabled['retrieval_plan']['enabled_directions']=[]
    update=getattr(nodes,name)(disabled)
    check.assertEqual(update['retrieval_results'][direction]['error_code'],'DIRECTION_DISABLED')
    fallback=getattr(nodes,name)(WorkflowState(original_question='PRIVATE_ORIGINAL'))
    check.assertEqual(fallback['retrieval_results'][direction]['query'],'PRIVATE_ORIGINAL')
print('PASS: 四路各写自己的方向、未实现/禁用明确标记、缺少改写时使用原问题')

outputs['node_load_history']['chat_history'][0]['content']='changed'
outputs['node_align_entities']['confirmed_entities'][0]['name']='changed'
check.assertEqual(state,before)
check.assertEqual(nodes.node_load_history({})['chat_history'],[])
check.assertEqual(nodes.node_align_entities({})['confirmed_entities'],[])
print('PASS: 历史和确认主体的嵌套副本隔离、缺省列表可独立调用')

text='\n'.join(logs.output)
for function in functions:
    check.assertIn(f'[{function.__name__}] 开始',text)
    check.assertIn(f'[{function.__name__}] 完成',text)
check.assertIn('耗时=',text)
for private in ['PRIVATE_QUESTION','PRIVATE_REWRITE','PRIVATE_HISTORY','PRIVATE_ENTITY','PRIVATE_CONTENT']:
    check.assertNotIn(private,text)
with check.assertLogs('zhanggui',level='ERROR') as errors:
    with check.assertRaises(KeyError):nodes.node_rewrite_query({})
check.assertIn('异常类型=KeyError','\n'.join(errors.output))
check.assertIn('位置=','\n'.join(errors.output))
print('PASS: 每个节点开始/结束/耗时及失败位置日志，业务正文不落日志')
