"""掌柜在组合模式下仍只有一个进程。停止文件仅关闭对应进程。"""
from pathlib import Path
import os
import sys
import threading
import time

import uvicorn

if __name__ == "__main__":
    stop = Path(os.environ["MEMORY_RUNTIME"]) / "zhanggui/stop"
    server = uvicorn.Server(uvicorn.Config("kb.web.file_import_service:app", host="127.0.0.1",
                             port=8000, workers=1, proxy_headers=False, access_log=False,
                             timeout_graceful_shutdown=45))

    def watch():
        while not server.should_exit:
            if stop.exists() and stop.read_text().strip() == str(os.getpid()):
                stop.unlink(missing_ok=True)
                server.should_exit = True
            time.sleep(.5)

    threading.Thread(target=watch, daemon=True).start()
    if "--p28-check" in sys.argv:
        import asyncio
        from kb.eval.manual_audit.gpu_preview import serve
        from kb.eval.manual_audit import phase28_run
        asyncio.run(serve(server, experiment=phase28_run))
    elif "--p27-check" in sys.argv:
        import asyncio
        from kb.eval.manual_audit.gpu_preview import serve
        asyncio.run(serve(server))
    elif "--customer-trial" in sys.argv or "--pairs-v2" in sys.argv:
        import asyncio
        from kb.eval.phase26.customer_trial import serve
        asyncio.run(serve(server,validate="--validate-customer" in sys.argv,
                          pairs_v2="--pairs-v2" in sys.argv))
    elif "--gpu-acceptance" in sys.argv or "--gpu-capacity" in sys.argv:
        import asyncio
        from kb.eval.phase26.accept_gpu import serve
        asyncio.run(serve(server,capacity_test="--gpu-capacity" in sys.argv))
    else:
        server.run()
