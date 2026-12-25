"""只使用临时证书、模拟数据、环回网络与 docker compose config。"""
import asyncio
from base64 import b64encode, b64decode
from functools import partial
import gzip
import hashlib
import json
from pathlib import Path
import os
import sys
import tempfile
import subprocess
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"deploy"/"recovery"))
import bundle
import channel
import client
import install
import restore

TEST_ID="ins-testonly"


class LocalChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)/TEST_ID
        self.folder.mkdir()

    def test_instance_guard(self):
        for instance in ("ins-6y5r8dzc", "ins-../../x", "other", ""):
            with self.assertRaises(ValueError):
                bundle.render(instance,self.folder)
        with patch.object(Path,"read_text",return_value="ins-different"):
            with self.assertRaisesRegex(RuntimeError,"Wrong CVM"):
                install.guard(TEST_ID)

    def test_channel_endpoints(self):
        from deploy.memory.check_server import addresses
        from settings import client_config
        config = client_config(bytes(32), {"MINIO_PUBLIC_BASE_URL":"http://old/bucket",
            "MINIO_ENDPOINT":"http://old", "MINIO_BUCKET":"bucket"}, self.folder/"db")
        raw = "".join(f"{k}={v}\n" for k,v in config.items()).encode()
        self.assertEqual(addresses(raw, None)[0], raw)
        with self.assertRaisesRegex(ValueError, "本机代理"):
            addresses(raw, "192.0.2.10")

    def test_init_mount(self):
        from unittest.mock import patch
        working = self.folder/"zhanggui-minio"
        with patch.object(install,"Path",return_value=self.folder),patch.object(install,"compose"),patch.object(install,"SRC",bundle.DEPLOY):
            old = os.umask(0o077)
            try:
                saved = install.configure("minio",["initialize.py"],{"MINIO_ROOT_PASSWORD":"fixture"},TEST_ID)
                self.assertEqual(saved,working)
                self.assertEqual((working/"initialize.py").read_bytes(),
                                 (bundle.DEPLOY/"minio/initialize.py").read_bytes().replace(b"\r\n",b"\n"))
                if os.name=="posix":
                    self.assertEqual((working/"initialize.py").stat().st_mode & 0o777,0o644)
                    self.assertEqual((working/".env").stat().st_mode & 0o777,0o600)
            finally:
                os.umask(old)

    def test_etcd_network(self):
        source=(bundle.DEPLOY/"milvus/compose.yaml").read_text(encoding="utf-8")
        result=install.bind_local(source)
        self.assertIn("--listen-client-urls=http://0.0.0.0:2379",result)
        self.assertIn("ETCD_ENDPOINTS: etcd:2379",result)
        self.assertIn("127.0.0.1:19530:19530",result)
        self.assertIn("127.0.0.1:3000:3000",result)
        self.assertEqual(install.bind_local(result),result)

    def test_mineru_dependencies(self):
        dockerfile=(bundle.DEPLOY/"Dockerfile").read_text(encoding="utf-8")
        self.assertIn("mineru==4.0.11",dockerfile)
        self.assertIn("docvortex==0.5.16",dockerfile)
        self.assertIn("import docvortex.image",dockerfile)

    def test_payload(self):
        job=bundle.render(TEST_ID,self.folder)
        self.assertLess(len(b64encode(job.encode())),65536)
        script=job.split("ZG_LINUX_JOB'\n")[1].split("\nZG_LINUX_JOB")[0]
        compile(script,"install-linux","exec")
        raw=gzip.decompress(b64decode(script.split("'''")[1]))
        self.assertIn(hashlib.sha256(raw).hexdigest(),script)
        allfiles=json.loads(raw)
        self.assertNotIn(b"PRIVATE KEY",raw)
        self.assertFalse(any(f.endswith(".env") for f in allfiles))
        definitions={k:"testplaceholder" for k in
             ("MONGO_APP_DATABASE","MINIO_ROOT_USER","MINIO_ROOT_PASSWORD","MINIO_APP_USER",
              "MINIO_APP_PASSWORD","STORAGE_USER","STORAGE_PASSWORD","MINERU_API_KEY")}
        (self.folder/".env").write_text("")
        for key in bundle.ALLOWED:
            source=install.bind_local(allfiles[key+"/compose.yaml"])
            self.assertNotRegex(source,r"0\.0\.0\.0:\d+:\d+")
            self.assertNotIn("119.45.",source)
            file=self.folder/"compose.yaml"
            file.write_text(source,encoding="utf-8")
            config=json.loads(subprocess.check_output(["docker","compose","--project-name","zg-test","--env-file",
                            str(self.folder/".env"),"-f",str(file),"config","--format","json"],
                           env={**os.environ,**definitions},cwd=self.folder,timeout=20))
            for service in config["services"].values():
                for port in service.get("ports",[]):
                    self.assertEqual(port.get("host_ip"),"127.0.0.1")
            if key=="milvus":
                self.assertFalse(config["services"]["etcd"].get("ports"))

    def test_receipt(self):
        bundle.sources(self.folder)
        key=bundle.local_key(self.folder/"receipt.key")
        server=bundle.certificate(bundle.local_key(self.folder/"server.key"),True)
        seed=os.urandom(32)
        data=seed+hashlib.sha256(server).digest()+TEST_ID.encode()
        encrypted=key.public_key().encrypt(data,padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
        line="ZG1."+b64encode(server).decode()+"."+b64encode(encrypted).decode()
        self.assertEqual(client.unpack(self.folder,line),(seed,server))
        with self.assertRaises(ValueError):
            client.unpack(self.folder,line.replace(b64encode(server).decode(),b64encode(server+b"X").decode()))

    def test_images(self):
        key="zhanggui-images/"+"a"*24+"/"+"b"*32+"/"+"d"*64+".jpg"
        url="http://old.invalid:9000/zhanggui-images/"+key+"?X-Amz-Signature=redacted"
        state={"chunks":[{"content":"![]("+url+")","pk":0,"import_version":"old"}]}
        with self.assertRaises(ValueError):
            restore.rewrite(state,{},"http://localhost/new")
        self.assertEqual(restore.rewrite(state,{key:1},"http://localhost/new"),{key})
        self.assertEqual(state["chunks"],[{"content":"![](http://localhost/new/"+key+")"}])

    def test_no_unverified_config_change(self):
        original=b"KEEP=yes\nMINIO_ENDPOINT=old\n"
        env=self.folder/".env"
        env.write_bytes(original)
        with patch.object(restore,"ROOT",self.folder):
            with self.assertRaises(ValueError):
                restore.activate(b"changed",{"MINIO_ENDPOINT":"new"},self.folder)
            self.assertEqual(env.read_bytes(),original)
            restore.activate(original,{"MINIO_ENDPOINT":"new"},self.folder)
            self.assertEqual((self.folder/"before.env").read_bytes(),original)
            self.assertEqual(env.read_bytes(),original.replace(b"old",b"new"))

    def test_mtls(self):
        bundle.sources(self.folder)
        server=bundle.certificate(bundle.local_key(self.folder/"server.key"),True)
        (self.folder/"server.crt").write_bytes(server)
        asyncio.run(self.roundtrip())

    async def roundtrip(self):
        async def echo(read,write):
            while data:=await read.read(1024):
                write.write(data)
                await write.drain()
            write.close()
        loopback="127.0.0.1"
        async def listen(callback,tls=None):
            s=await asyncio.start_server(callback,loopback,0,ssl=tls)
            return s,s.sockets[0].getsockname()[1]
        echo_srv,echo_port=await listen(echo)
        async with echo_srv:
            secured,port=await listen(partial(channel.relay,loopback,echo_port,None),
                                      channel.context(self.folder, True))
            async with secured:
                local,endpoint=await listen(partial(channel.relay,loopback,port,
                                                    channel.context(self.folder,False)))
                async with local:
                    reader,writer=await asyncio.open_connection(loopback,endpoint)
                    msg=os.urandom(128*1024)
                    writer.write(msg)
                    await writer.drain()
                    self.assertEqual(await asyncio.wait_for(reader.readexactly(len(msg)),4),msg)
                    writer.close()
                    await writer.wait_closed()
                import ssl
                unauth=ssl.create_default_context(cafile=str(self.folder/"server.crt"))
                try:
                    rd,wr=await asyncio.open_connection(loopback,port,ssl=unauth,
                                                         server_hostname="zhanggui.internal")
                    wr.write(b"unauthorized")
                    await wr.drain()
                    self.assertEqual(await asyncio.wait_for(rd.read(30),3),b"")
                    wr.close()
                except (ConnectionError,ssl.SSLError):
                    pass


if __name__=="__main__":
    unittest.main()
