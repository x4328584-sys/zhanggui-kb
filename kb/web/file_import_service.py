"""教程 Web 服务：文件页、批量上传、后台主图和状态轮询。"""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import os
import re
from threading import Lock
import traceback
import uuid

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from image_processing import create_minio_client, load_image_config
from kb.import_process.item_services import load_item_config, missing_item_settings
from kb.milvus_client import _sdk_operation, milvus_client
from kb.web.task_utils import TaskStore
from main_graph import run_main_graph
from nodes import validate_source, read_markdown_text
from state import WorkflowState
from workflow_logging import configure_logging, logger, log_step, _run_id

ROOT = Path(__file__).resolve().parents[2]
PAGE = Path(__file__).with_name('import.html')


@dataclass(frozen=True)
class WebConfig:
    output_dir: Path = ROOT/'outputs'/'web'
    max_file_bytes: int = 100*1024*1024
    max_files: int = 10
    cors_origins: tuple[str, ...] = ('http://127.0.0.1:5500','http://localhost:5500')
    minio_pdf_dir: str = 'zhanggui-images/pdf_files'


def load_web_config() -> WebConfig:
    """读取Web参数，复用既有模型/MinIO/Milvus配置，不将密钥放进任务状态。"""
    maximum = int(os.getenv('WEB_MAX_FILE_BYTES', str(100*1024*1024)))
    files = int(os.getenv('WEB_MAX_FILES', '10'))
    prefix = os.getenv('MINIO_PDF_DIR', 'zhanggui-images/pdf_files').strip('/')
    if not 1 <= maximum <= 1024**3 or not 1 <= files <= 100:
        raise ValueError('Web上传限制配置无效')
    if not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*',prefix):
        raise ValueError('MINIO_PDF_DIR格式无效')
    output = Path(os.getenv('WEB_OUTPUT_DIR', 'outputs/web')).expanduser()
    output = output if output.is_absolute() else ROOT/output
    origins = tuple(s.strip() for s in os.getenv('WEB_CORS_ORIGINS',
                    'http://127.0.0.1:5500,http://localhost:5500').split(',') if s.strip())
    return WebConfig(output.resolve(), maximum, files, origins, prefix)


def validate_upload_name(filename: str | None) -> str:
    """拒绝路径穿越及Windows特殊名称，仅接受PDF/UTF-8 Markdown。"""
    if (not filename or len(filename) > 120 or filename != filename.strip()
            or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]',filename)
            or filename.endswith(('.', ' '))
            or filename.split('.')[0].upper() in {'CON','PRN','AUX','NUL',
                *(f'COM{i}' for i in range(1,10)), *(f'LPT{i}' for i in range(1,10))}
            or Path(filename).suffix.lower() not in {'.pdf','.md','.markdown'}):
        raise HTTPException(400, '请上传名称有效的 PDF 或 Markdown 文件')
    return filename


@log_step
def save_uploaded_file(file: UploadFile, target: Path, max_bytes: int) -> int:
    """1MiB分块落盘，限制大小，校验实际内容；失败移除本次不完整文件。"""
    size = 0
    try:
        with target.open('xb') as stream:
            while data := file.file.read(1024*1024):
                size += len(data)
                if size > max_bytes:
                    raise HTTPException(413, '文件超过上传大小限制')
                stream.write(data)
                if size % (8*1024*1024) == 0:
                    logger.info('[save_uploaded_file] 写入进度 | 字节=%d',size)
        try:
            validate_source(target)
            if target.suffix.lower() != '.pdf':
                read_markdown_text(target)
        except (ValueError, UnicodeError):
            raise HTTPException(400, '文件为空或内容格式不正确，Markdown请使用UTF-8编码') from None
    except Exception:
        target.unlink(missing_ok=True)
        raise
    logger.info('[save_uploaded_file] 保存完成 | 字节=%d | 位置=%s',size,target)
    return size


@log_step
def archive_source_file(task_id: str, source: Path, config: WebConfig) -> None:
    """MinIO原文件归档；任务ID隔离同日同名文件，沿用已授权桶和前缀。"""
    image_config = load_image_config()
    object_name = f'{config.minio_pdf_dir}/{source.parent.parent.name}/{task_id}/{source.name}'
    with _sdk_operation('upload_source_minio'):
        client = create_minio_client(image_config)
        client.fput_object(image_config.minio_bucket, object_name, str(source),
                          content_type='application/pdf' if source.suffix.lower()=='.pdf' else 'text/markdown')
    logger.info('[archive_source_file] 原文件归档完成 | 任务=%s',task_id)


@log_step
def execute_import(state: WorkflowState, output_dir: Path, progress_callback) -> WorkflowState:
    """调用现有main_graph全流程及验收；PDF只能走已配置的MinerU API。"""
    item_config = load_item_config()
    missing = missing_item_settings(item_config)
    if missing:
        logger.error('[execute_import] 缺少配置项=%s','、'.join(missing))
        raise ValueError('导入配置不完整')
    return run_main_graph(state,output_dir,image_config=load_image_config(),item_config=item_config,
        api_url=os.getenv('MINERU_API_URL'),api_key=os.getenv('MINERU_API_KEY',''),
        tier=os.getenv('MINERU_TIER','basic'),progress_callback=progress_callback)


def run_graph_task(task_id: str, local_dir: str, local_file_path: str, *, service) -> None:
    """后台串行推理，轮询不受阻；逐节点更新进度，失败隔离后继续其他任务。"""
    token = _run_id.set(task_id)
    try:
        logger.info('[run_graph_task] 等待导入执行槽 | 任务=%s',task_id)
        with service.import_lock:
            service.tasks.change(task_id,status='processing')
            try:
                def progress(node: str, phase: str) -> None:
                    service.tasks.change(task_id,node=node,phase=phase)
                state = WorkflowState(task_id=task_id,source_path=Path(local_file_path))
                result = service.graph_runner(state,Path(local_dir),progress)
                if result.get('milvus_import_status') != 'complete':
                    raise ValueError('主图未确认完整入库')
                service.tasks.change(task_id,status='completed',result={
                    'chunks':len(result.get('chunks',[])), 'collection':result.get('chunk_storage_collection')})
            except Exception as error:
                frames = traceback.extract_tb(error.__traceback__)
                location = ' -> '.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in frames)
                logger.error('[run_graph_task] 失败 | 类型=%s | 位置=%s',type(error).__name__,location)
                service.tasks.change(task_id,status='failed')
    finally:
        _run_id.reset(token)


def get_import_page() -> FileResponse:
    """返回与API同源的导入页面。"""
    if not PAGE.is_file():
        logger.error('[get_import_page] 页面文件缺失')
        raise HTTPException(404,'import.html page not found')
    logger.info('[get_import_page] 返回导入页面')
    return FileResponse(PAGE,media_type='text/html')


def upload_files(request: Request, background_tasks: BackgroundTasks,
                 files: list[UploadFile] = File(...)) -> dict:
    """教程/upload接口：先本地保存和MinIO归档，再登记后台图任务。"""
    service = request.app.state
    config = service.config
    task_ids, prepared = [], []
    try:
        if not files or len(files) > config.max_files:
            raise HTTPException(400, f'每次上传1至{config.max_files}个文件')
        for file in files:
            validate_upload_name(file.filename)
            if file.size is not None and file.size > config.max_file_bytes:
                raise HTTPException(413,'文件超过上传大小限制')
        for file in files:
            task_id = str(uuid.uuid4())
            task_ids.append(task_id)
            service.tasks.create(task_id,file.filename)
            service.tasks.change(task_id,node='upload_file',phase='running')
            directory = config.output_dir/datetime.now().strftime('%Y%m%d')/task_id
            directory.mkdir(parents=True,exist_ok=False)
            target = directory/file.filename
            save_uploaded_file(file,target,config.max_file_bytes)
            try:
                service.archiver(task_id,target,config)
            except Exception as error:
                logger.warning('[upload_files] MinIO归档失败，继续本地处理 | 任务=%s | 类型=%s',
                               task_id,type(error).__name__)
                service.tasks.change(task_id,warning='原文件MinIO归档失败，已保留本地文件继续处理。')
            service.tasks.change(task_id,node='upload_file',phase='done')
            prepared.append((task_id,str(directory),str(target)))
        for args in prepared:
            background_tasks.add_task(run_graph_task,*args,service=service)
        logger.info('[upload_files] 上传完成 | 任务数=%d',len(task_ids))
        return {'code':200,'message':f'Files uploaded successfully, total: {len(task_ids)}','task_ids':task_ids}
    except Exception as error:
        for task_id in task_ids:
            service.tasks.change(task_id,status='failed')
        if isinstance(error,HTTPException):
            raise
        logger.error('[upload_files] 保存失败 | 类型=%s',type(error).__name__)
        raise HTTPException(500,'文件保存失败，请查看服务日志') from None
    finally:
        for file in files:
            file.file.close()


def get_task_progress(task_id: str, request: Request) -> dict:
    """返回教程状态字段，未知任务返回404；不返回全文状态、向量和签名URL。"""
    try:
        return {'code':200,**request.app.state.tasks.snapshot(task_id)}
    except KeyError:
        raise HTTPException(404,'任务不存在或服务重启后已清除') from None


def create_app(*, config: WebConfig | None = None, graph_runner=None, archiver=None,
               query_runner=None, query_history_store=None, query_execution_mode=None) -> FastAPI:
    """组装导入与检索服务；每个app实例独立，单worker运行。"""
    from app.query_process.api.query_service import QueryService, router as query_router

    @asynccontextmanager
    async def lifespan(application):
        load_dotenv(ROOT/'.env',override=False)
        application.state.config = config or load_web_config()
        application.state.config.output_dir.mkdir(parents=True,exist_ok=True)
        configure_logging(application.state.config.output_dir)
        logger.info('[web_service] 服务启动 | 内存任务模式 | 导入推理并发=1 | 查询模式=%s',
                    application.state.query_service.execution_mode)
        from app.customer_memory.api import start
        try:
            await start(application.state.query_service)
            yield
        finally:
            if getattr(application.state.query_service, "memory", None):
                await application.state.query_service.memory.close()
            if hasattr(application.state, "tei"):
                await application.state.tei.close()
            await application.state.query_service.close()
            await run_in_threadpool(milvus_client.close)
            logger.info('[web_service] 服务关闭')

    # 仅加载.env配置，不连接服务、不加载模型。
    load_dotenv(ROOT/'.env',override=False)
    resolved = config or load_web_config()
    application = FastAPI(title='掌柜智库',description='PDF/MD 导入与 LangGraph 查询服务',lifespan=lifespan)
    application.state.config = resolved
    application.state.tasks = TaskStore()
    application.state.import_lock = Lock()
    application.state.graph_runner = graph_runner or execute_import
    application.state.archiver = archiver or archive_source_file
    application.state.query_service = QueryService(runner=query_runner, history_store=query_history_store,
                                                   execution_mode=query_execution_mode)
    application.add_middleware(CORSMiddleware,allow_origins=list(resolved.cors_origins),
                               allow_credentials=False,allow_methods=['GET','POST','DELETE'],
                               allow_headers=['Content-Type','Last-Event-ID'])
    application.add_api_route('/import.html',get_import_page,methods=['GET'],response_class=FileResponse)
    application.add_api_route('/upload',upload_files,methods=['POST'],summary='文件上传接口')
    application.add_api_route('/status/{task_id}',get_task_progress,methods=['GET'],summary='任务状态查询')
    from app.customer_memory import tei, api
    tei.install(application)
    if os.getenv("ZG_MEMORY_ENABLED") == "1":
        application.include_router(api.router)
        if os.getenv("ZG_P32_PREVIEW") == "1":
            application.include_router(api.router, prefix="/p32", include_in_schema=False)
    application.include_router(query_router)
    return application


app = create_app()

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=int(os.getenv('WEB_PORT','8000')))
