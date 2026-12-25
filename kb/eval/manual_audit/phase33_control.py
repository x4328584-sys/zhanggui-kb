"""一次性 P32 试用会话对照，只验证跨会话即时引用和刷新回读。"""
from datetime import datetime
import os
from pathlib import Path
from .catalog import execute, info
from .phase30_holdout import digest
from .phase30_independent import exclusive
from .phase32_live import Live, require
from .phase33_compare import revision
from .phase33_live import DEST


def main():
    require(not os.getenv("ZG_MEMORY_USERS") and os.getenv("RAG_QUERY_PROFILE")=="p26-subject","control")
    live=Live()
    report=dict(app=revision(),script=digest(Path(__file__)),checks=live.checks,turns=live.turns,
                finished=False,cleaned=False,profile="p32-combined",route="p32_preview")
    try:
        live.bind()
        sid=live.session()
        live.query(sid,"我办公室有20个人，每个月打印3000页。","office")
        live.query(sid,"需要支持双面打印。","duplex")
        after=live.settled()
        ids={m["document_id"] for m in after}
        hits=live.recall("我们办公室有多少人、每月打印多少页、要用什么打印功能？")
        live.check("source",len(ids)==3 and all(live.document(d)==200 for d in ids))
        live.check("recall_three",len(ids & hits)==3)
        new=live.session()
        result=live.query(new,"按我之前的要求推荐打印机。","cross")
        refs=result.get("memory_refs",[])
        live.check("used",len([r for r in refs if r["cited"]])==3)
        # Live.query 已检查首次归档回读，再取一次确认持久化与顽固错误。
        msg,=(m for m in live.messages(new) if m["role"]=="assistant")
        live.check("history_memory",bool(refs) and refs==msg.get("memory_refs",[]))
        live.check("dual",bool(result["citations"]) and len(set(result["names"]))==2)
        report["finished"]=True
    finally:
        try:
            live.cleanup()
            report.update(cleaned=live.bound,tasks=getattr(live,"tasks",{}))
        finally:
            live.http.close()
            if live.mongo._client:
                live.mongo._client.close()
            report["failures"]=[k for k,v in live.checks.items() if v is False]
            path=DEST/("control_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
            exclusive(path,report)
            info(f"saved {path.name} clean={report['cleaned']}")


if __name__=="__main__":
    execute(main)
