"""单进程后台任务状态；锁保护，快照复制，不保存全文工作流状态。"""
from copy import deepcopy
from threading import RLock
from time import monotonic

from state import validate_task_id
from workflow_logging import logger


class TaskStore:
    def __init__(self):
        self._tasks = {}
        self._lock = RLock()

    def create(self, task_id: str, filename: str) -> None:
        """上传前登记独立 pending 任务；重复标识拒绝。"""
        validate_task_id(task_id)
        with self._lock:
            if task_id in self._tasks:
                raise ValueError('任务编号重复')
            self._tasks[task_id] = dict(task_id=task_id, filename=filename, status='pending',
                done_list=[], running_list=[], warnings=[], error=None, result=None,
                started_at=monotonic(), finished_at=None)
        logger.info('[task_create] 任务=%s | 状态=pending', task_id)

    def change(self, task_id: str, *, status: str | None = None,
               node: str | None = None, phase: str | None = None,
               warning: str | None = None, result: dict | None = None) -> None:
        """原子更新状态与节点列表；终态清空运行中节点，错误仅返回固定提示。"""
        transitions = {'pending': {'processing','failed'}, 'processing': {'completed','failed'},
                       'completed': set(), 'failed': set()}
        with self._lock:
            task = self._tasks[task_id]
            if status is not None and status not in transitions[task['status']]:
                raise ValueError('非法任务状态变化')
            if node is not None:
                if phase not in {'running','done'} or task['status'] in {'completed','failed'}:
                    raise ValueError('非法节点进度变化')
                if phase == 'running':
                    task['running_list'] = [node]
                else:
                    if node not in task['done_list']:
                        task['done_list'].append(node)
                    task['running_list'] = [n for n in task['running_list'] if n != node]
            if warning and warning not in task['warnings']:
                task['warnings'].append(warning)
            if result is not None:
                task['result'] = deepcopy(result)
            if status:
                task['status'] = status
                if status in {'completed','failed'}:
                    task['running_list'] = []
                    task['finished_at'] = monotonic()
                if status == 'failed':
                    task['error'] = '导入失败，请通过任务编号查看服务日志。'
        logger.info('[task_change] 任务=%s | 状态变化=%s | 节点=%s | 阶段=%s', task_id, status, node, phase)

    def snapshot(self, task_id: str) -> dict:
        """返回脱离内部可变列表的状态快照；未知任务由接口转换成404。"""
        with self._lock:
            task = deepcopy(self._tasks[task_id])
        end = task.pop('finished_at') or monotonic()
        task['elapsed_seconds'] = round(end-task.pop('started_at'), 3)
        logger.debug('[task_snapshot] 任务=%s | 状态=%s | 完成节点=%d',
                     task_id, task['status'], len(task['done_list']))
        return task
