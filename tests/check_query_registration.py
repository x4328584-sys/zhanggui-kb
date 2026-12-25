"""查询节点登记与独立调用检查，不连接主图边或真实服务。"""

import asyncio
from copy import deepcopy
import inspect
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.graph import StateGraph
from state import WorkflowState, RetrievalGraphState
from kb.query_process.registry import get_query_node_registry, register_query_nodes
from kb.query_process.main_graph import create_query_graph

check=TestCase()
expected={'node_item_name_confirm','node_search_embedding','node_search_embedding_hyde','node_web_search_mcp',
          'node_query_kg','node_rrf','node_rerank','node_answer_output','node_query_plan','node_execute_query_plan'}
registry=get_query_node_registry()
check.assertEqual(set(registry),expected)
check.assertEqual({k for k,f in registry.items() if not inspect.iscoroutinefunction(f)},
                  {"node_search_embedding","node_rerank"})
copy=get_query_node_registry();copy.clear()
check.assertEqual(set(get_query_node_registry()),expected)
with check.assertLogs('zhanggui',level='INFO') as initialization_logs:
    graph=create_query_graph()
check.assertIsInstance(graph,StateGraph)
check.assertIs(graph.state_schema,WorkflowState)
check.assertIs(RetrievalGraphState,WorkflowState)
fresh=create_query_graph()
check.assertIsNot(graph,fresh)
graph.add_node('isolated_probe',lambda s:{})
check.assertNotIn('isolated_probe',fresh.nodes)
graph=fresh
alias_graph=StateGraph(RetrievalGraphState)
check.assertIs(register_query_nodes(alias_graph),alias_graph)
check.assertEqual(set(graph.nodes),expected)
check.assertFalse(graph.edges)
check.assertFalse(graph.waiting_edges)
check.assertFalse(graph.branches)
with check.assertRaises(ValueError):register_query_nodes(graph)
check.assertEqual(set(graph.nodes),expected)
collision=StateGraph(WorkflowState)
collision.add_node('node_rrf',lambda s:{})
with check.assertRaises(ValueError):register_query_nodes(collision)
check.assertEqual(set(collision.nodes),{'node_rrf'})
with check.assertRaises(ValueError):register_query_nodes(StateGraph(dict))
initialization_text='\n'.join(initialization_logs.output)
check.assertIn('[create_query_graph] 开始',initialization_text)
check.assertIn('[create_query_graph] 完成',initialization_text)
check.assertIn('类型=WorkflowState',initialization_text)
check.assertIn('节点数=10',initialization_text)
print('PASS: 主图初始化、10个唯一节点登记、共享状态、构建器隔离、重名预检、无边或编译')

state=WorkflowState(original_question='PRIVATE_QUESTION',rewritten_question='PRIVATE_REWRITE',rewritten_query='PRIVATE_REWRITE',
    query_execution_mode='stub',
    chat_history=[{'role':'user','content':'PRIVATE_HISTORY'}],
    confirmed_entities=[{'entity_id':'1','name':'PRIVATE_NAME','source':'user'}],
    retrieval_results={'question_vector':{'query':'PRIVATE_REWRITE','chunks':[{'content':'PRIVATE_LOCAL'}],
                                          'status':'complete'},
                       'web_search':{'query':'PRIVATE_REWRITE','chunks':[{'content':'PRIVATE_WEB'}],
                                     'status':'complete'}},
    retrieved_chunks=[{'content':'PRIVATE_RRF'}],reranked_chunks=[{'content':'PRIVATE_RERANK'}])
before=deepcopy(state)
outputs={}
with patch('socket.create_connection',side_effect=AssertionError('No network')) as network:
    with check.assertLogs('zhanggui',level='INFO') as logs:
        for name,function in registry.items():
            if inspect.iscoroutinefunction(function):
                outputs[name]=asyncio.run(function(state))
            else:
                outputs[name]=function(state)
            check.assertEqual(outputs[name]['query_node_trace'],[name])
            check.assertEqual(state,before)
    network.assert_not_called()
check.assertEqual(outputs['node_item_name_confirm']['intent_status'],'pending')
check.assertEqual(outputs['node_item_name_confirm']['rewritten_question'],state['original_question'])
for name,direction in [('node_search_embedding','question_vector'),('node_search_embedding_hyde','hyde_vector'),
                        ('node_web_search_mcp','web_search'),
                        ('node_query_kg','knowledge_graph')]:
    result=outputs[name]['retrieval_results']
    check.assertEqual(set(result),{direction})
    check.assertEqual(result[direction]['status'],'skipped')
    check.assertEqual(result[direction]['chunks'],[])
check.assertEqual(outputs['node_rrf']['retrieved_chunks'],[])
check.assertEqual(outputs['node_rerank']['reranked_chunks'],[])
check.assertEqual(outputs['node_answer_output']['answer_status'],'stub')
check.assertEqual(outputs['node_answer_output']['answer'],'')
kg=registry['node_query_kg']
disabled_state=deepcopy(state)
disabled_state['retrieval_plan']={'enabled_directions':['question_vector']}
disabled_before=deepcopy(disabled_state)
disabled_output=asyncio.run(kg(disabled_state))
check.assertEqual(disabled_output['retrieval_results']['knowledge_graph']['error_code'],'DIRECTION_DISABLED')
check.assertEqual(outputs['node_query_kg']['retrieval_results']['knowledge_graph']['error_code'],'STUB_NOT_IMPLEMENTED')
check.assertEqual(disabled_state,disabled_before)
print('PASS: 指定模块独立调用、局部更新与输入不变、未实现标记、不伪造结果或写外部服务')

text='\n'.join(logs.output)
for name in expected:
    check.assertIn(f'[{name}] 开始',text)
    check.assertIn(f'[{name}] 完成',text)
check.assertNotIn('PRIVATE_',text)
check.assertIn('本地候选数=1',text)
check.assertIn('RRF候选数=1 | Web候选数=1',text)
async_node=registry['node_web_search_mcp']
with check.assertNoLogs('zhanggui',level='INFO'):
    coroutine=async_node(state)
with check.assertLogs('zhanggui',level='INFO') as async_logs:
    asyncio.run(coroutine)
check.assertIn('[node_web_search_mcp] 完成','\n'.join(async_logs.output))
with check.assertLogs('zhanggui',level='WARNING') as errors:
    check.assertEqual(asyncio.run(async_node({})), {})
check.assertIn('rewritten_query 缺失或为空','\n'.join(errors.output))
print('PASS: 同步/异步生命周期日志、await执行后才完成、失败类型与位置、业务正文脱敏')
