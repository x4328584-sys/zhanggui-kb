"""复用已备份的正文和双向量写入新集合；不调用解析或大模型。"""
import argparse
from dataclasses import replace
import json
import math
from pathlib import Path
import tempfile

from dotenv import load_dotenv
from kb.import_process.item_services import load_item_config
from kb.import_process.milvus_auto_import import prepare_import_chunks, auto_chunk_schema
from kb.import_process.node_import_milvus import node_import_milvus
from kb.milvus_client import MilvusClientManager, _sdk_operation
from kb.milvus_versions import VersionRegistry, version_filter
from workflow_logging import configure_logging, logger, log_step


@log_step
def reimport_saved_chunks(backup: Path, collection_name: str, output_dir: Path, *, verify_only: bool = False) -> dict:
    """只向指定新集合导入一份已存文档，核对每片业务字段/主键/双向量并实测检索。"""
    raw = backup.read_bytes()
    state = json.loads(raw.decode('utf-8'))
    settings = replace(load_item_config(), milvus_chunk_collection=collection_name)
    manager = MilvusClientManager(settings)
    try:
        client = manager.get_client()
        with _sdk_operation('reimport_new_collection_guard'):
            if not verify_only and client.has_collection(collection_name, timeout=settings.timeout):
                raise ValueError('目标集合已存在；请选择新的集合名称，避免覆盖已有业务版本')
        logger.info('[reimport_saved_chunks] 开始 | 复用切片=%d | 模型调用=0', len(state['chunks']))
        if verify_only:
            if state.get('chunk_storage_collection') != collection_name:
                raise ValueError('核验备份不属于指定集合')
            update = {**state, 'milvus_import_result_path': backup}
            logger.info('[reimport_saved_chunks] 只核验已入库结果，不重复插入')
        else:
            update = node_import_milvus(state, settings=settings, output_dir=output_dir, client=client)
        final = {**state, **update}
        registry = VersionRegistry(settings)
        with registry.transaction() as db:
            active = db.execute('SELECT version FROM active WHERE scope=? AND item=?',
                                (registry.scope, final['item_name'])).fetchone()
            if active is None or active[0] != final['milvus_import_version']:
                raise ValueError('备份并非当前生效版本')
        expected = {r['source_chunk_id']: r for r in prepare_import_chunks(final, settings)['records']}
        ids = set(update['chunk_storage_record_ids'])
        with _sdk_operation('reimport_full_readback'):
            actual_schema = client.describe_collection(collection_name, timeout=settings.timeout)
            if [f['name'] for f in actual_schema['fields']] != [f['name'] for f in auto_chunk_schema(settings,1024)[0].to_dict()['fields']]:
                raise ValueError('实际字段顺序不匹配')
            iterator = client.query_iterator(collection_name,
                filter=version_filter(final['item_name'], final['milvus_import_version']),
                output_fields=['*'], batch_size=512, consistency_level='Strong', timeout=settings.timeout)
            rows = []
            try:
                while batch := iterator.next(): rows.extend(batch)
            finally:
                iterator.close()
        if len(rows) != len(expected) or {r['pk'] for r in rows} != ids:
            raise ValueError('回读数量或主键不匹配')
        for row in rows:
            record = expected[row['source_chunk_id']]
            if any(row[k] != v for k,v in record.items() if k not in {'dense','sparse'}):
                raise ValueError('回读正文或关联字段不匹配')
            if len(row['dense']) != 1024 or not all(math.isclose(a,b,rel_tol=1e-6,abs_tol=1e-7) for a,b in zip(row['dense'], record['dense'], strict=True)):
                raise ValueError('回读稠密向量不匹配')
            sparse = {int(k):v for k,v in row['sparse'].items()}
            if set(sparse) != set(record['sparse']) or not all(math.isclose(sparse[k],v,rel_tol=1e-6,abs_tol=1e-7) for k,v in record['sparse'].items()):
                raise ValueError('回读稀疏向量不匹配')
        for index in {0, len(final['chunks'])//2, len(final['chunks'])-1}:
            chunk = final['chunks'][index]
            reqs = manager.build_hybrid_search_requests(chunk['dense_vector'], chunk['sparse_vector'])
            hits = manager.hybrid_search(reqs, collection_name=collection_name)
            if not hits or not hits[0] or any(h['pk'] not in ids or not all(k in h.get('entity',{}) for k in ('file_title','item_name','content')) for h in hits[0]):
                raise ValueError('业务字段默认返回或混合检索失败')
        if backup.read_bytes() != raw: raise ValueError('源备份发生变化')
        report = {'status':'PASS', 'collection':collection_name, 'chunks':len(rows),
                  'first_columns':['pk','file_title','item_name','content'], 'model_calls':0,
                  'dense_sparse_verified':True, 'hybrid_probes':3, 'source_unchanged':True,
                  'active_version':final['milvus_import_version'],
                  'backup':str(final['milvus_import_result_path'])}
        path = output_dir/'report.json'
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        logger.info('[reimport_saved_chunks] 核验通过 | 数量=%d | 报告=%s',len(rows),path)
        return report
    finally:
        manager.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--collection', required=True)
    parser.add_argument('--verify-only', action='store_true', help='仅核验该集合已发布的入库备份，不重新写入')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    load_dotenv(root/'.env', override=False)
    (root/'outputs').mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix='schema_v3_', dir=root/'outputs'))
    configure_logging(output)
    try:
        reimport_saved_chunks(args.backup, args.collection, output, verify_only=args.verify_only)
    except Exception as error:
        logger.error('[reimport_main] 失败 | 异常类型=%s',type(error).__name__)
        return 1
    print('PASS:',output/'report.json')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
