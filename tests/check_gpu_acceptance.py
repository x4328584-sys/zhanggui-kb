"""同卡验收边界。仅离线运行，不启动数据库，不请求模型。"""
import asyncio
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from kb.eval.phase26 import accept_gpu as gpu, gpu_quality as quality
from kb.eval.phase25.common import get
from app.query_process.tuning import current_query_tuning


class AcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def test_no_false_pass(self):
        row=dict(both=10,gold=10,bank_deleted=True,rejected=0,timeouts=0,
                 callback_status={"embed_200":11,"rerank_200":10})
        self.assertTrue(gpu.passed(row))
        full=dict(row,pairs=32,both=32,gold=32,callback_status={"embed_200":33,"rerank_200":32})
        self.assertTrue(gpu.passed(full))
        self.assertFalse(gpu.passed(dict(full,both=31)))
        self.assertFalse(gpu.passed(dict(full,callback_status=row["callback_status"])))
        for change in (dict(both=9),dict(gold=9),dict(bank_deleted=False),dict(rejected=1),
                       dict(timeouts=1),dict(callback_status={"embed_200":10}),
                       dict(callback_status={**row["callback_status"],"embed_503":1})):
            self.assertFalse(gpu.passed({**row,**change}))

    async def test_restore_after_error(self):
        sent=[]
        async def send(event):
            sent.append(event["status"])
        async def original(scope,receive,send):
            await send({"type":"http.response.start","status":200})
        done=asyncio.Event()
        config=SimpleNamespace(loaded_app=original)
        server=SimpleNamespace(config=config,started=False)
        async def serve():
            server.started=True
            await done.wait()
        server.serve=serve
        observed=[]
        async def fail(pool,calls,*,capacity_test):
            self.assertFalse(capacity_test)
            wrapped=config.loaded_app
            await wrapped({"path":"/internal/embedding/embed"},None,send)
            await wrapped({"path":"/health"},None,send)
            observed.append((calls,wrapped))
            done.set()
            raise RuntimeError("simulated")
        fake=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(tei=object())))
        with patch.dict(sys.modules,{"kb.web.file_import_service":fake}),patch.object(gpu,"check",fail):
            await asyncio.wait_for(gpu.serve(server),3)
        self.assertIs(config.loaded_app,original)
        calls,old=observed[0]
        await old({"path":"/internal/embedding/embed"},None,send)
        self.assertEqual(dict(calls),{"embed_200":1})
        self.assertEqual(sent,[200,200,200])

    async def test_quality_denominators_and_profile_isolation(self):
        cases=quality.developer_cases()
        docs={}
        for c in cases:
            for ref in c["evidence"]:
                key=(ref["item_name"],ref["source_chunk_id"])
                doc=docs.setdefault(key,dict(pk=len(docs)+1,content="",item_name=key[0],source_chunk_id=key[1]))
                doc["content"]+=ref["quote"]
        cat=SimpleNamespace(documents=lambda keys:docs,check=lambda:None)
        async def ask(graph,text,profile):
            return dict(answer_status="needs_clarification",context_chunks=[]),dict(total=5)
        previous=current_query_tuning()
        with tempfile.TemporaryDirectory() as out,patch.object(quality,"ask",ask), \
                patch.object(quality,"build_query_graph",return_value=object()), \
                patch.object(quality,"load_intent_config",return_value=SimpleNamespace(temperature=0)), \
                patch.object(quality,"log"),patch("torch.cuda.reset_peak_memory_stats"), \
                patch("torch.cuda.max_memory_allocated",return_value=0),patch.object(quality,"judge",new_callable=AsyncMock) as judge:
            await quality.evaluate(cat,Path(out))
            reports=get(Path(out)/"quality.json")
            judge.assert_not_awaited()
        self.assertEqual(set(reports),{"baseline","p25-subject","p26-subject"})
        self.assertIs(current_query_tuning(),previous)
        for r in reports.values():
            s=r["summary"]
            self.assertEqual(s["failures"],0)
            self.assertEqual((s["total"],s["positive"],s["complete"],s["negative_success"]),(50,46,0,0))


if __name__=="__main__":
    unittest.main()
