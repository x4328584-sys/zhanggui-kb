"""独立的普通会话上线检查。旧盲测登记和测量结果只读。"""
from datetime import datetime
import os
from pathlib import Path

from app.query_process.tuning import PROFILES, current_query_tuning

from .catalog import active, execute, info
from .phase30_holdout import digest
from .phase30_independent import exclusive
from .phase32_live import citations, require
from .phase33_compare import OUT, revision, stats
from .phase33_live import Trial, dialogue

DEST=OUT.parent/"p34_release"


def check_archive(live):
    """验证替换与遗忘后的引用仍按原编号返回，普通页不能回显旧事实或替代值。"""
    turns={}
    for sid in live.sids:
        for message in live.messages(sid):
            if message["role"]=="assistant":
                turns[message["query_id"]]=message
    checked=redacted=active_count=0
    for qid,row in turns.items():
        doc=live.col.find_one({"query_id":qid,"memory_scope":live.scope,"role":"assistant"},
                              {"memory_refs":1})
        stored=doc.get("memory_refs",[]) if doc else []
        if not stored:
            continue
        visible=row.get("memory_refs",[])
        require(len(stored)==len(visible),"archive_count")
        for i,(key,m) in enumerate(zip(stored,visible,strict=True),1):
            require(m["marker"]==f"M{i}" and m["cited"]==(f"[M{i}]" in row["text"]),"archive_markers")
            fact=live.db.memory_records.find_one({"scope":live.scope,"_id":key},{"status":1,"fact_text":1})
            require(fact and key not in str(m),"no_private_ids")
            if fact["status"]=="active":
                require(m["text"]==fact["fact_text"],"active_text")
                active_count+=1
            else:
                require(m["text"]=="该条记忆已失效" and m["category"]=="","redaction")
                redacted+=1
            checked+=1
    live.check("archive_redaction",redacted>=2 and active_count>=2)
    return dict(checked=checked,redacted=redacted,active=active_count)


def run(person,profile):
    versions=active()
    app=revision()
    live=Trial(person)
    report=dict(profile=profile,default=os.getenv("ZG_VERIFY_DEFAULT")=="1",app=app,
                manual_first=current_query_tuning().manual_first,
                tool=digest(Path(__file__)),person=person,finished=False,cleaned=False,
                checks=live.checks,turns=live.turns)
    path=DEST/(profile+"_"+person+"_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    try:
        live.bind()
        if person=="manual":
            report["quality"]=citations(live)
            if report["manual_first"]:
                log=Path(os.environ["MEMORY_RUNTIME"])/"zhanggui"/"server.err"
                # 启动脚本每轮重建日志。仅记录次数，禁止复制日志正文。
                with log.open(encoding="utf8",errors="replace") as stream:
                    report["manual_routes"]=sum("原因=p33_manual" in line for line in stream)
                live.check("server_manual_first",report["manual_routes"]>0)
        else:
            dialogue(live,versions)
            report["archive"]=check_archive(live)
        times=[r for r in live.turns if r["stream"]]
        report.update(first=stats(r["first_ms"] for r in times),final=stats(r["final_ms"] for r in times))
        require(app==revision() and versions==active(),"unchanged")
        report["finished"]=True
    finally:
        try:
            live.cleanup()
            report.update(cleaned=live.bound,tasks=getattr(live,"tasks",{}))
        finally:
            live.http.close()
            live.peer.close()
            if live.mongo._client:
                live.mongo._client.close()
            report["failures"]=[k for k,v in live.checks.items() if v is False]
            exclusive(path,report)
            info(f"saved {path.name} clean={report['cleaned']} checks_failed={len(report['failures'])}")
    return report["finished"] and report["cleaned"] and not report["failures"]


def main():
    DEST.mkdir(exist_ok=True,parents=True)
    profile=os.environ["RAG_QUERY_PROFILE"]
    require(profile in ("p32-combined","p33-local"),"release_profile")
    expected="p33-local" if os.getenv("ZG_VERIFY_DEFAULT")=="1" else profile
    require(current_query_tuning()==PROFILES[expected],"release_flags")
    people=("memory",) if os.getenv("ZG_ACCEPT_MEMORY_ONLY")=="1" else ("manual","memory")
    info(f"release check profile={profile}")
    require(all(run(person,profile) for person in people),"release_failed")


if __name__=="__main__":
    execute(main)
