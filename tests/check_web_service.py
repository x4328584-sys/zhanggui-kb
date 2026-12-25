"""三个真实HTTP路由与后台生命周期；远程模型/存储用可控替身。"""
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from kb.web.file_import_service import create_app, WebConfig, archive_source_file
from kb.web.task_utils import TaskStore
from main_graph import run_main_graph
from kb.import_process.node_document_split import SplitConfig
from check_main_graph import recognize_fixture
from check_milvus_versions import settings, MemoryClient

check=TestCase()


def run_checks():
    passed=[]
    with TemporaryDirectory() as temporary, ExitStack() as cleanup:
        cleanup.callback(logging.shutdown)
        root=Path(temporary)
        config=WebConfig(output_dir=root/'web',max_file_bytes=1000,max_files=2)
        archived=[]
        def archive(task_id,path,conf): archived.append((task_id,path,path.read_bytes()))
        def runner(state,out,progress):
            check.assertTrue(Path(state['source_path']).is_file())
            for node in ['dispatch_task','read_markdown','process_images','node_document_split',
                         'node_item_name_recognition','node_import_milvus','verify_result']:
                progress(node,'running');progress(node,'done')
            return {'milvus_import_status':'complete','chunks':[{'pk':123,'chunk_id':'source'}],
                    'chunk_storage_collection':'zhanggui_chunks_bge_m3_auto_v3'}
        app=create_app(config=config,graph_runner=runner,archiver=archive)
        with TestClient(app) as client:
            check.assertEqual(client.get('/import.html').status_code,200)
            paths=client.get('/openapi.json').json()['paths']
            check.assertEqual(set(paths),{'/import.html','/upload','/status/{task_id}',
                                         '/query.html','/chat.html','/query','/stream/{session_id}',
                                         '/history/{session_id}','/health'})
            check.assertIn('multipart/form-data',paths['/upload']['post']['requestBody']['content'])
            check.assertEqual(client.get('/status/unknown').status_code,404)
            check.assertEqual(client.post('/upload').status_code,422)
            response=client.post('/upload',files=[('files',('same.md',b'# A','text/markdown')),
                                                 ('files',('same.md',b'# B','text/markdown'))])
            check.assertEqual(response.status_code,200)
            ids=response.json()['task_ids']; check.assertEqual(len(set(ids)),2)
            check.assertNotEqual(archived[0][1],archived[1][1])
            for task in ids:
                status=client.get('/status/'+task).json()
                check.assertEqual(status['status'],'completed');check.assertEqual(status['running_list'],[])
                check.assertEqual(len(status['done_list']),8);check.assertEqual(status['result']['chunks'],1)
            snap=app.state.tasks.snapshot(ids[0]);snap['done_list'].clear()
            check.assertEqual(len(app.state.tasks.snapshot(ids[0])['done_list']),8)
            allowed=client.options('/upload',headers={'Origin':'http://localhost:5500','Access-Control-Request-Method':'POST'})
            check.assertEqual(allowed.headers['access-control-allow-origin'],'http://localhost:5500')
            check.assertEqual(client.options('/upload',headers={'Origin':'https://unknown.invalid',
                              'Access-Control-Request-Method':'POST'}).status_code,400)
            passed.append('导入路由与检索路由共存、同名多文件隔离、状态快照、终态清理、CORS')
            for name,data,code in [('x.txt',b'text',400),('../x.md',b'text',400),('AUX.md',b'text',400),
                                   ('bad.pdf',b'not pdf',400),('empty.md',b'',400),('bad.md',b'\xff',400),
                                   ('big.md',b'a'*1001,413)]:
                check.assertEqual(client.post('/upload',files={'files':(name,data)}).status_code,code,name)
            check.assertEqual(client.post('/upload',files=[('files',(str(i)+'.md',b'a')) for i in range(3)]).status_code,400)
            passed.append('非法类型/穿越/空文件/伪PDF/非UTF8/大小/数量限制')
            original=app.state.graph_runner
            app.state.archiver=Mock(side_effect=RuntimeError('PRIVATE-KEY'))
            def mixed(state,out,progress):
                if Path(state['source_path']).name=='fail.md':
                    progress('dispatch_task','running');raise RuntimeError('PRIVATE-KEY')
                return original(state,out,progress)
            app.state.graph_runner=mixed
            response=client.post('/upload',files=[('files',('fail.md',b'first')),('files',('good.md',b'second'))])
            first,second=[client.get('/status/'+i).json() for i in response.json()['task_ids']]
            check.assertEqual(first['status'],'failed');check.assertEqual(first['running_list'],[])
            check.assertNotIn('PRIVATE-KEY',str(first));check.assertTrue(first['warnings'])
            check.assertEqual(second['status'],'completed')
            passed.append('MinIO失败继续本地处理、单任务失败隔离、无秘密返回')
            entered,release=Event(),Event();known=[]
            def pending(state,out,progress):
                known.append(state['task_id']);progress('dispatch_task','running');entered.set()
                if not release.wait(10): raise RuntimeError('test timeout')
                return original(state,out,progress)
            app.state.graph_runner=pending
            responses=[]
            worker=Thread(target=lambda:responses.append(client.post('/upload',files={'files':('wait.md',b'text')})))
            worker.start()
            try:
                check.assertTrue(entered.wait(5))
                progress=client.get('/status/'+known[0]).json()
                check.assertEqual(progress['status'],'processing');check.assertEqual(progress['running_list'],['dispatch_task'])
            finally:
                release.set();worker.join(10)
            check.assertFalse(worker.is_alive());check.assertEqual(responses[0].status_code,200)
            passed.append('后台执行期间HTTP轮询可用、完成前不伪报成功')

        # 完整API → 真实LangGraph → 真实切分/状态合并 → 内存Milvus，只有远程服务替身。
        conf=replace(settings,milvus_version_db=str(root/'versions.sqlite3'))
        memory=MemoryClient()
        from types import SimpleNamespace
        def real_graph(state,out,progress):
            return run_main_graph(state,out,image_config=SimpleNamespace(requests_per_minute=30,
                vl_base_url='https://web-test.example/v1',vl_api_key='fake-test-key',vl_model='test-vision'),
                item_config=conf,split_config=SplitConfig(max_chars=1200,min_chars=1),progress_callback=progress)
        integrated=create_app(config=replace(config,output_dir=root/'integrated'),graph_runner=real_graph,archiver=archive)
        with patch('kb.import_process.node_item_name_recognition.node_item_name_recognition',side_effect=recognize_fixture), \
             patch('kb.import_process.node_md_img.node_md_img',return_value={'image_results':[],'image_warnings':[]}), \
             patch('main_graph.milvus_client.get_client',return_value=memory),TestClient(integrated) as client:
            response=client.post('/upload',files={'files':('integration.md','# 说明\n\n网关接入步骤。\n\n## 配置\n\n连接网关。'.encode())})
            task_id=response.json()['task_ids'][0]
            result=client.get('/status/'+task_id).json()
            check.assertEqual(result['status'],'completed')
            check.assertEqual(result['done_list'],['upload_file','dispatch_task','read_markdown','process_images',
                'node_document_split','node_item_name_recognition','node_import_milvus','verify_result'])
            check.assertEqual(result['result']['chunks'],2)
            passed.append('HTTP上传→真实LangGraph→v3主键回填→回读/检索验收→完成状态')
        logs='\n'.join(p.read_text(encoding='utf-8') for p in root.rglob('*.log'))
        check.assertNotIn('PRIVATE-KEY',logs)
        check.assertNotIn('网关接入步骤',logs)
    for item in passed: print('PASS:',item)
    print('PASS groups:',len(passed))


if __name__=='__main__':run_checks()
