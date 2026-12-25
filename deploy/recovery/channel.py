"""仅转发指定的四个应用服务。CVM 端强制客户证书，开发机端固定服务器证书。"""
import asyncio
from contextlib import suppress
from functools import partial
from pathlib import Path
import ssl

# (主机回环地址上的容器端口, 云端加密端口和本机客户端端口)
PORTS = ((8000, 18000), (9000, 19000), (19530, 19531), (27017, 27018))


def context(directory, server):
    purpose = ssl.Purpose.CLIENT_AUTH if server else ssl.Purpose.SERVER_AUTH
    peer = directory / ("client.crt" if server else "server.crt")
    own = directory / ("server" if server else "client")
    ctx = ssl.create_default_context(purpose, cafile=str(peer))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(own.with_suffix(".crt"), own.with_suffix(".key"))
    return ctx


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def relay(host, port, tls, reader, writer):
    other = None
    tasks = []
    try:
        peer, other = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=tls,
            server_hostname="zhanggui.internal" if tls else None), 12)
        tasks = [asyncio.create_task(copy(reader, other)), asyncio.create_task(copy(peer, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (TimeoutError, OSError, ssl.SSLError) as err:
        print("[WARNING] connection", port, type(err).__name__, flush=True)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for stream in (other, writer):
            if stream:
                stream.close()
                with suppress(OSError, TimeoutError):
                    await asyncio.wait_for(stream.wait_closed(), 2)


async def serve(directory, remote=None, ready=None, ports=PORTS):
    server = remote is None
    ctx = context(directory, server)
    listeners = []
    try:
        for internal, external in ports:
            callback = partial(relay, remote or "127.0.0.1", internal if server else external,
                               None if server else ctx)
            listener = await asyncio.start_server(callback, "0.0.0.0" if server else "127.0.0.1",
                                                 external, ssl=ctx if server else None)
            listeners.append(listener)
        print("[INFO] TLS endpoints ready", len(listeners), flush=True)
        if ready:
            ready.set()
        await asyncio.gather(*(s.serve_forever() for s in listeners))
    finally:
        for listener in listeners:
            listener.close()
            await listener.wait_closed()


if __name__ == "__main__":
    asyncio.run(serve(Path(__file__).resolve().parent))
