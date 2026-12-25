"""只在临时目录作为 sitecustomize 加载。对已审脚本提供 Python 层检查。"""
import os
from pathlib import Path
import socket
import sys


def _arguments(command):
    if not isinstance(command, str):
        return list(command)
    if os.name != "nt":
        return [command]
    # Windows 审计事件给出拼接后的命令行，保留带空格的路径和 -c 后的完整代码。
    import ctypes as ct
    split = ct.windll.shell32.CommandLineToArgvW
    split.argtypes = [ct.c_wchar_p, ct.POINTER(ct.c_int)]
    split.restype = ct.POINTER(ct.c_wchar_p)
    count = ct.c_int()
    args = split(command, ct.byref(count))
    if not args:
        return []
    try:
        return args[:count.value]
    finally:
        ct.windll.kernel32.LocalFree(ct.cast(args, ct.c_void_p))


def _skips_guard(args):
    options = iter(args)
    for arg in options:
        if not arg.startswith("-") or arg in ("-", "--"):
            break
        if arg == "--check-hash-based-pycs":
            next(options, None)
            continue
        for i, flag in enumerate(arg[1:], 1):
            if flag in "ISE":
                return True
            if flag in "cm":
                return False
            if flag in "XW":
                if i == len(arg) - 1:
                    next(options, None)
                break
    return False


def _install():
    marker = Path(os.environ["OFFLINE_MARKER"])
    job_name = os.environ.pop("OFFLINE_JOB", None)
    if job_name:
        from offline_job import enroll
        enroll(job_name)

    def deny(reason):
        # 不携带路径、地址、参数或异常消息。脚本吞掉异常后仍可判失败。
        (marker / reason).touch()
        raise PermissionError(reason)

    def internal_pair():
        frame = sys._getframe(1)
        code = getattr(socket.socketpair, "__code__", None)
        while frame:
            if frame.f_code is code:
                return True
            frame = frame.f_back
        return False

    def audit(event, args):
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            name = os.path.basename(os.fsdecode(args[0])).casefold().rstrip(" .")
            if name == ".env" or name.startswith(".env."):
                deny("env_read")
        elif event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
            # urllib3 导入时尝试绑定 ::1 探测 IPv6。直接报告不可用，既不绑定也不算业务监听。
            caller = sys._getframe(1)
            if (event == "socket.bind" and args[1] == ("::1", 0)
                    and caller.f_code.co_name == "_has_ipv6"
                    and caller.f_globals.get("__name__") == "urllib3.util.connection"):
                raise OSError()
            if not internal_pair():
                deny("network_listen" if event == "socket.bind" else "network_connect")
        elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
                       "socket.getnameinfo"):
            if not internal_pair():
                deny("network_dns")
        elif event == "subprocess.Popen":
            exe, command, _, env = args
            context = os.environ if env is None else env
            tokens = _arguments(command)
            if (not tokens or Path(exe or tokens[0]) != Path(sys.executable)
                    or not context.get("OFFLINE_MARKER") or not context.get("PYTHONPATH")
                    or _skips_guard(tokens[1:])):
                deny("child_process")
            # 嵌套门禁自测可以新建一个受控工作区。普通子进程须继承同一启动保护。
            path = Path(context["PYTHONPATH"].split(os.pathsep)[0]) / "sitecustomize.py"
            if path.read_bytes() != Path(__file__).read_bytes():
                deny("child_process")
        elif event in ("os.system", "os.exec", "os.spawn", "os.posix_spawn"):
            deny("child_process")

    listen = socket.socket.listen

    def guarded_listen(sock, *args, **kwargs):
        if not internal_pair():
            deny("network_listen")
        return listen(sock, *args, **kwargs)

    sys.addaudithook(audit)
    socket.socket.listen = guarded_listen
    # 禁止从脚本父目录、用户主目录等自动发现开发机配置。
    try:
        import dotenv
        import dotenv.main
    except ImportError:
        pass
    else:
        dotenv.find_dotenv = dotenv.main.find_dotenv = lambda *args, **kwargs: ""
    (marker / ("ready-" + str(os.getpid()))).touch()


if __name__ == "sitecustomize":
    try:
        _install()
    except BaseException:
        os._exit(125)
