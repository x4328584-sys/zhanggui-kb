"""已提取手册清单的可恢复批量导入，复用现有解析、图片、向量节点。"""
from __future__ import annotations

import argparse
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from threading import Event, Thread
import time
import traceback
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from app.tool.repair_manual_batch_vectors import STAGE as RECOGNITION_STAGE, repair_batch_vectors
from nodes import dispatch_task, parse_pdf
from image_processing import process_images, load_image_config, get_shared_image_limiter, create_minio_client
from kb.import_process.item_services import load_item_config, missing_item_settings
from kb.import_process.node_document_split import node_document_split
from kb.import_process.node_item_name_recognition import node_item_name_recognition
from kb.milvus_client import milvus_client, _sdk_operation
from workflow_logging import configure_logging, logger, _run_id


class PartialChunkEmbeddings(ValueError):
    """主体已入库，切片向量部分成功，允许检查正式备份。"""


def save_json(path: Path, value: dict) -> None:
    """原子保存批次清单或阶段数据，完整正文只进入数据文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + '.part')
    with partial.open('w', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, default=str, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    partial.replace(path)


def run_stage(row, stage, function, manifest, manifest_path, validate=None):
    """定期输出阶段进度，仅记录编号、阶段和耗时。"""
    started, stopped = time.monotonic(), Event()
    row.update(status='processing', stage=stage)
    save_json(manifest_path, manifest)
    logger.info('[manual_batch] 文件=%d/%d | 阶段=%s | 开始', row['index'], len(manifest['files']), stage)
    def heartbeat():
        while not stopped.wait(20):
            logger.info('[manual_batch] 文件=%d/%d | 阶段=%s | 等待中 | 耗时=%.1fs',
                        row['index'], len(manifest['files']), stage, time.monotonic()-started)
    worker = Thread(target=copy_context().run, args=(heartbeat,), daemon=True)
    worker.start()
    try:
        result = function()
        if validate is not None:
            validate(result)
        row.setdefault('stage_seconds', {})[stage] = round(time.monotonic()-started, 2)
        logger.info('[manual_batch] 文件=%d/%d | 阶段=%s | 完成 | 耗时=%.1fs',
                    row['index'], len(manifest['files']), stage, time.monotonic()-started)
        return result
    finally:
        stopped.set()
        worker.join()


def prepare_document(row, manifest, manifest_path, image_config, item_config):
    """逐阶段恢复；完成向量后才允许发布，使用原始PDF路径保留文件身份。"""
    directory = manifest_path.parent / 'tasks' / f"{row['index']:03d}"
    directory.mkdir(parents=True, exist_ok=True)
    checkpoint = directory / 'checkpoint.json'
    source = Path(row['source_path']).resolve(strict=True)
    with source.open('rb') as stream:
        from hashlib import file_digest
        if file_digest(stream, 'sha256').hexdigest() != row['sha256']:
            raise ValueError('source_content_changed')
    def read_checkpoint():
        payload = json.loads(checkpoint.read_text(encoding='utf8'))
        state, done = payload['state'], payload['completed_stages']
        if (state.get('task_id') != row['task_id'] or Path(state.get('source_path','')).resolve()!=source
                or not isinstance(done,list) or len(done)!=len(set(done))):
            raise ValueError('checkpoint_identity_mismatch')
        return state, done
    if checkpoint.exists():
        state, done = read_checkpoint()
    else:
        row['task_id'] = row.get('task_id') or str(uuid4())
        state, done = {'source_path': row['source_path'], 'task_id': row['task_id']}, []
    def stage(name, operation, validate=None):
        nonlocal state
        if name in done:
            return
        update = run_stage(row, name, lambda: operation(deepcopy(state)), manifest, manifest_path,
                           (lambda result:validate({**state,**result})) if validate else None)
        merged = {**state, **update}
        state = merged
        done.append(name)
        save_json(checkpoint, {'state':state, 'completed_stages':done})
        save_json(manifest_path, manifest)
    stage('dispatch_task', dispatch_task)
    def archive(s):
        prefix=os.getenv('MINIO_PDF_DIR','zhanggui-images/pdf_files').strip('/')
        object_name=f"{prefix}/manuals_batch/{manifest_path.parent.name}/{row['index']:03d}/{row['filename']}"
        with _sdk_operation('archive_manual_pdf'):
            create_minio_client(image_config).fput_object(image_config.minio_bucket,object_name,
                str(s['source_path']),content_type='application/pdf')
        return {'source_object_name':object_name}
    stage('archive_source',archive)
    stage('parse_pdf', lambda s:parse_pdf(s, directory, api_url=os.environ['MINERU_API_URL'],
        api_key=os.getenv('MINERU_API_KEY',''),tier=os.getenv('MINERU_TIER','basic'),timeout_seconds=3600))
    def validate_images(s):
        if s.get('image_warnings'):
            raise ValueError('image_processing_incomplete')
    stage('process_images', lambda s:process_images(s, settings=image_config, version_managed=True,
        limiter=get_shared_image_limiter(image_config)), validate_images)
    stage('node_document_split', lambda s:node_document_split(s, output_dir=directory))
    def validate_embeddings(s):
        if (s.get('item_recognition_source') == 'llm' and s.get('item_storage_status') == 'stored'
                and s.get('chunk_embedding_status') == 'partial' and s.get('chunk_embedding_failed_ids')
                and not s.get('item_missing_settings')):
            raise PartialChunkEmbeddings('partial_chunk_embeddings')
        if (s.get('item_recognition_source')!='llm' or s.get('item_storage_status')!='stored'
                or s.get('chunk_embedding_status')!='complete' or s.get('chunk_embedding_failed_ids')
                or s.get('item_missing_settings')):
            raise ValueError('recognition_or_vectors_incomplete')
    if RECOGNITION_STAGE not in done:
        has_backup = any(directory.glob('items_*/chunks.json'))
        resume_vectors = row.get('stage') == RECOGNITION_STAGE and (
            row.get('status') == 'failed' or has_backup)
        if not resume_vectors:
            try:
                stage(RECOGNITION_STAGE, lambda s: node_item_name_recognition(
                    s, settings=item_config, output_dir=directory), validate_embeddings)
            except PartialChunkEmbeddings:
                resume_vectors = True
                has_backup = any(directory.glob('items_*/chunks.json'))
        if resume_vectors:
            if not has_backup:
                raise ValueError('no_official_item_backup')
            # 修复器对目标行和原断点做并发校验，要求清单已持久化为失败。
            row.update(status='failed', stage=RECOGNITION_STAGE)
            save_json(manifest_path, manifest)
            logger.warning('[manual_batch] 文件=%d | 恢复主体阶段，校验完整备份或检查部分失败切片', row['index'])
            repair_batch_vectors(manifest_path, row['index'], item_config)
            state, done = read_checkpoint()
            if RECOGNITION_STAGE not in done:
                raise ValueError('repair_stage_not_committed')
            validate_embeddings(state)
    key = sha256((row['filename'].casefold()+'\n'+row['sha256']).encode()).hexdigest()
    state['batch_document_key'] = key
    for chunk in state['chunks']:
        chunk['batch_document_key'] = key
        chunk['source_file_sha256'] = row['sha256']
    save_json(checkpoint, {'state':state, 'completed_stages':done})
    row.update(status='prepared',stage='prepared',checkpoint=str(checkpoint),item_name=state['item_name'],
               chunks=len(state['chunks']),images=len(state.get('image_results',[])),batch_document_key=key)
    save_json(manifest_path, manifest)
    return state, directory


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('manifest',type=Path)
    parser.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--limit',type=int)
    parser.add_argument('--retry-failed',action='store_true')
    args=parser.parse_args()
    manifest_path=args.manifest.resolve(strict=True)
    load_dotenv(ROOT/'.env',override=False)
    configure_logging(manifest_path.parent)
    image_config, item_config=load_image_config(),load_item_config()
    if missing_item_settings(item_config) or not os.getenv('MINERU_API_URL'):
        raise ValueError('missing_import_configuration')
    manifest=json.loads(manifest_path.read_text(encoding='utf8'))
    lock=manifest_path.parent/'.batch.lock'
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.write(fd,str(os.getpid()).encode());os.close(fd)
    manifest.update(status='running',last_started_at=datetime.now().isoformat())
    handled=consecutive_failures=0
    try:
        for row in manifest['files']:
            if row['status']=='completed' or (args.prepare_only and row['status']=='prepared'):
                continue
            if row['status']=='failed' and not args.retry_failed:
                continue
            if args.limit is not None and handled>=args.limit:
                break
            row['task_id']=row.get('task_id') or str(uuid4())
            token=_run_id.set(row['task_id'])
            try:
                row.pop('error',None)
                state,directory=prepare_document(row,manifest,manifest_path,image_config,item_config)
                if not args.prepare_only:
                    from app.tool.manual_batch_publish import publish_preserving_documents
                    def validate_publication(update):
                        if update.get('milvus_import_status')!='complete':
                            raise ValueError('publication_not_confirmed')
                    update=run_stage(row,'publish_preserving_documents',lambda:publish_preserving_documents(
                        state,item_config,directory),manifest,manifest_path,validate=validate_publication)
                    if state.get('image_results'):
                        from kb.import_process.image_retention import after_image_publication
                        after_image_publication(state, update, item_config, image_config)
                    save_json(directory/'publication.json',update)
                    row.update(status='completed',stage='completed',publication_path=str(directory/'publication.json'),
                               import_version=update.get('milvus_import_version'),
                               result={k:v for k,v in update.items() if k!='chunks' and isinstance(v,(str,int,float,bool,type(None)))})
                consecutive_failures=0
            except Exception as error:
                locations=[f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(error.__traceback__)]
                row.update(status='failed',error={'type':type(error).__name__,'locations':locations})
                consecutive_failures+=1
                logger.error('[manual_batch] 文件=%d | 阶段=%s | 失败类型=%s | 位置=%s',
                             row['index'],row.get('stage'),type(error).__name__,' -> '.join(locations))
            finally:
                handled+=1
                save_json(manifest_path,manifest)
                _run_id.reset(token)
            if consecutive_failures>=3:
                logger.error('[manual_batch] 连续3份失败，暂停批次以检查服务状态')
                break
        counts={name:sum(r['status']==name for r in manifest['files']) for name in ('pending','processing','prepared','completed','failed')}
        manifest.update(status='completed' if counts['completed']==len(manifest['files']) else 'incomplete',counts=counts)
        save_json(manifest_path,manifest)
        logger.info('[manual_batch] 批次阶段结束 | 完成=%d | 待发布=%d | 失败=%d | 报告=%s',
                    counts['completed'],counts['prepared'],counts['failed'],manifest_path)
    finally:
        try:
            milvus_client.close()
        finally:
            lock.unlink(missing_ok=True)
    return not counts['failed']


if __name__=='__main__':
    raise SystemExit(0 if main() else 1)
