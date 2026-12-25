"""pk 列布局、源编号稳定和旧备份兼容；完全离线。"""
from copy import deepcopy
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_milvus_versions import settings, state, MemoryClient
from kb.import_process.milvus_auto_import import auto_chunk_schema, prepare_import_chunks, ensure_auto_chunk_collection

check = TestCase()
schema = auto_chunk_schema(settings, 1024)[0].to_dict()
check.assertEqual([f['name'] for f in schema['fields'][:4]], ['pk','file_title','item_name','content'])
check.assertTrue(schema['auto_id'])
check.assertTrue(schema['fields'][0]['is_primary'])
check.assertNotIn('chunk_id', [f['name'] for f in schema['fields']])
old = deepcopy(state)
for i, chunk in enumerate(old['chunks']):
    chunk.update(chunk_id=100+i, source_chunk_id='c'+str(i), pk=999)
before = deepcopy(old)
prepared = prepare_import_chunks(old, settings)
check.assertEqual(old, before)
check.assertEqual([c['chunk_id'] for c in prepared['chunks']], ['c0','c1','c2'])
check.assertTrue(all('pk' not in c and c['file_title'] == state['file_title'] for c in prepared['chunks']))
check.assertTrue(all('pk' not in r and 'pk' not in r['metadata'] for r in prepared['records']))
bad = deepcopy(state); bad['chunks'][0]['source_chunk_id'] = 'different'
with check.assertRaises(ValueError): prepare_import_chunks(bad, settings)
del old['chunks'][0]['source_chunk_id']
with check.assertRaises(ValueError): prepare_import_chunks(old, settings)
client = MemoryClient()
legacy = deepcopy(schema); legacy['fields'][0]['name'] = 'chunk_id'
client.describe_collection = Mock(return_value=legacy)
with check.assertRaises(ValueError): ensure_auto_chunk_collection(client, settings, 1024)
check.assertNotIn('insert', client.events)
print('PASS: 前四列顺序、pk自增、旧备份兼容、源编号稳定、不修改输入、旧Schema拒绝')
