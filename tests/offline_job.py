"""Windows 作业对象。由真正运行脚本的 Python 自行加入，避免只管到 venv 启动器。"""
import ctypes as ct
from ctypes import wintypes as wt
import os
import time
from uuid import uuid4


class _BasicLimits(ct.Structure):
    _fields_ = [("process_time", ct.c_longlong), ("job_time", ct.c_longlong),
                ("flags", wt.DWORD), ("min_ws", ct.c_size_t), ("max_ws", ct.c_size_t),
                ("process_limit", wt.DWORD), ("affinity", ct.c_size_t),
                ("priority", wt.DWORD), ("scheduling", wt.DWORD)]


class _Limits(ct.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", ct.c_uint64 * 6),
                ("memory", ct.c_size_t * 4)]


class _Accounting(ct.Structure):
    _fields_ = [("times", ct.c_int64 * 4), ("faults", wt.DWORD), ("total", wt.DWORD),
                ("active", wt.DWORD), ("terminated", wt.DWORD)]


def _api(name, result, *args):
    fn = getattr(ct.WinDLL("kernel32", use_last_error=True), name)
    fn.restype, fn.argtypes = result, args

    def call(*values):
        value = fn(*values)
        if not value:
            raise ct.WinError(ct.get_last_error())
        return value
    return call


if os.name == "nt":
    create = _api("CreateJobObjectW", wt.HANDLE, ct.c_void_p, wt.LPCWSTR)
    set_info = _api("SetInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD)
    query = _api("QueryInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p,
                 wt.DWORD, ct.c_void_p)
    open_job = _api("OpenJobObjectW", wt.HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR)
    assign = _api("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)
    current = _api("GetCurrentProcess", wt.HANDLE)
    terminate = _api("TerminateJobObject", wt.BOOL, wt.HANDLE, wt.UINT)
    close = _api("CloseHandle", wt.BOOL, wt.HANDLE)


def enroll(name):
    handle = open_job(1, False, name)  # JOB_OBJECT_ASSIGN_PROCESS
    try:
        assign(handle, current())
    finally:
        close(handle)


class Job:
    def __init__(self):
        self.name = "Local\\offline-" + uuid4().hex
        self.handle = create(None, self.name)
        limit = _Limits()
        limit.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        try:
            set_info(self.handle, 9, ct.byref(limit), ct.sizeof(limit))
        except BaseException:
            close(self.handle)
            raise

    def active(self):
        info = _Accounting()
        query(self.handle, 1, ct.byref(info), ct.sizeof(info), None)
        return info.active

    def finish(self):
        try:
            if self.active():
                terminate(self.handle, 124)
                deadline = time.monotonic() + 4
                while self.active():
                    if time.monotonic() >= deadline:
                        raise TimeoutError()
                    time.sleep(0.03)
        finally:
            close(self.handle)
