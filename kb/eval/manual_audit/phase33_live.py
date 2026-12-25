"""正式 HTTP 与记忆验收。只使用这次进程临时映射的合成客户。"""
import json
import os
import re
import traceback
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.customer_memory.engine import Engine
from app.customer_memory.queue import identity
from app.query_process.citation_check import indices
from app.query_process.tuning import PROFILES, current_query_tuning
from kb.history import MongoHistoryStore
from .catalog import ROOT, active, backup, execute, fingerprint, info
from .phase30_holdout import digest
from .phase30_independent import exclusive
from .phase32_live import BASE, BANKS, Live, citations, evidence_id, require
from .phase33_compare import ARMS, OUT, revision, stats

DEST = OUT.parent / "p33_acceptance"
POLICIES = ("p26-subject", *ARMS)


class TimeStream:
    def __init__(self,response,client):
        self.response,self.client=response,client

    def raise_for_status(self):
        return self.response.raise_for_status()

    def iter_lines(self):
        event=""
        for line in self.response.iter_lines():
            if line.startswith("event:"):
                event=line[6:].strip()
            if line.startswith("data:"):
                now=perf_counter_ns()
                if event=="delta" and not self.client.first and json.loads(line[5:])["text"].strip():
                    self.client.first=now
                if event=="final":
                    self.client.final=now
            yield line


class Local(httpx.Client):
    """验证请求目的地址，客户令牌只发掌柜端口。"""
    def __init__(self,token):
        self.token=token
        self.first=self.final=None
        super().__init__(base_url=BASE,trust_env=False,timeout=145,follow_redirects=False)

    def build_request(self,*args,**kwargs):
        req=super().build_request(*args,**kwargs)
        url=req.url
        require(url.scheme=="http" and url.host=="127.0.0.1" and url.port in (8000,8888),"local_url")
        if url.port==8000:
            req.headers["Authorization"]="Bearer "+self.token
        else:
            require(str(url).startswith(BANKS),"bank_url")
        return req

    @contextmanager
    def stream(self,*args,**kwargs):
        with super().stream(*args,**kwargs) as response:
            yield TimeStream(response,self)


def temporary(person):
    batch=os.environ["ZG_ACCEPT_RUN"]
    require(re.fullmatch("[0-9a-f]{32}",batch) and person in ("manual","memory"),"batch")
    raw=os.environ["ZG_ACCEPT_"+person.upper()]
    require(re.fullmatch("[0-9a-f]{64}",raw),"token_format")
    name="accept_"+batch+"/"+person
    require(json.loads(os.environ["ZG_MEMORY_USERS"])[sha256(raw.encode()).hexdigest()]==name,"mapping")
    return identity("customer",name),raw


class Trial(Live):
    def __init__(self,person):
        self.scope,token=temporary(person)
        _,peer=temporary("manual" if person=="memory" else "memory")
        require(peer!=token,"distinct_identities")
        self.bank=Engine.bank(self.scope)
        self.http=Local(token)
        self.peer=Local(peer)
        self.mongo=MongoHistoryStore(timeout_ms=8000)
        require(urlsplit(self.mongo._uri).hostname=="127.0.0.1","local_channel")
        self.col=self.mongo._get_collection()
        self.db=self.col.database
        self.sids,self.qids=set(),set()
        self.checks,self.turns={},[]
        self.bound=False

    def get(self,path,**kw):
        # 复用 Live.settled 时，对应普通服务的令牌身份路径。
        if path=="/p32/memories":
            path="/memories"
        return super().get(path,**kw)

    def session(self):
        sid=str(uuid4())
        require(not self.col.find_one({"session_id":sid},{"_id":1}),"unused_session")
        self.sids.add(sid)
        return sid

    def bind(self):
        for col in (self.db.memory_sessions,self.db.memory_records,self.db.memory_tasks):
            require(not col.find_one({"scope":self.scope},{"_id":1}),"unused_scope")
        require(not self.has_bank(),"unused_bank")
        with httpx.Client(base_url=BASE,trust_env=False,timeout=15) as guest:
            require(guest.get("/memories").status_code==401,"anon_guard")
            require(guest.get("/internal/embedding/info").status_code==403,"gpu_guard")
        require(self.http.get("/memories",headers={"Origin":"http://other.test"}).status_code==403,"origin")
        require(self.get("/memories")["total"]==0,"empty_bank")
        self.bound=True
        sid=self.session()
        self.query(sid,"我第一次问了什么？","empty",stream=False)
        require(self.peer.get("/history/"+sid).status_code==404,"peer_session")

    def query(self,sid,text,tag,*,stream=True):
        require(sid in self.sids and self.bound,"session_guard")
        self.http.first=self.http.final=None
        start=perf_counter_ns()
        resp=self.http.post("/query",json={"session_id":sid,"query":text,"is_stream":stream})
        require(resp.status_code==(202 if stream else 200),tag+"_post")
        out=resp.json()
        qid=out["query_id"]
        self.qids.add(qid)
        if stream:
            events,parts=[],[]
            with self.http.stream("GET","/stream/"+sid,params={"query_id":qid}) as sse:
                sse.raise_for_status()
                event=""
                for line in sse.iter_lines():
                    if line.startswith("event:"):
                        event=line[6:].strip()
                    elif line.startswith("data:"):
                        data=json.loads(line[5:])
                        require(data.get("session_id")==sid and data.get("query_id")==qid,"frame_scope")
                        if event=="delta":
                            parts.append(data["text"])
                        if event=="final":
                            events.append(data)
            require(len(events)==1 and parts and "".join(parts)==events[0]["answer"],tag+"_stream")
            out=events[0]
        require(out.get("status") in ("completed","needs_clarification")
                and out["history_persisted"] and out["history_assistant_saved"],tag+"_complete")
        require(self.db.memory_sessions.find_one({"_id":sid,"scope":self.scope},{"_id":1}),"trial_binding")
        saved,=(m for m in self.messages(sid) if m["query_id"]==qid and m["role"]=="assistant")
        require(saved["text"]==out["answer"] and saved["citations"]==out["citations"],tag+"_history_body")
        refs=out.get("memory_refs",[])
        matches=saved.get("memory_refs",[])==refs
        if refs or not matches:
            self.checks["history_memory"]=self.checks.get("history_memory",True) and matches
            stored=self.col.find_one({"session_id":sid,"memory_scope":self.scope,"query_id":qid,
                                      "role":"assistant"},{"memory_refs":1})
            require(stored and len(stored.get("memory_refs",[]))==len(refs),"stored_references")
        marks=indices(out["answer"])
        mrefs=set(re.findall(r"\[(M\d+)\]",out["answer"]))
        valid=all(1<=i<=len(out["citations"]) for i in marks) and mrefs=={r["marker"] for r in refs if r["cited"]}
        self.checks["valid_markers"]=self.checks.get("valid_markers",True) and valid
        row=dict(tag=tag,stream=stream,status=out["status"],sources=len(out["citations"]),
                 marked=len(marks),memory_refs=len(refs),memory_cited=len(mrefs),
                 items=len(saved["item_names"]),reloaded=True,refs_reloaded=matches,valid_markers=valid,
                 ms=round((perf_counter_ns()-start)/1e6))
        self.turns.append(row)
        if stream:
            first,last=self.http.first,self.http.final
            require(first and last and start<=first<=last,"stream_clock")
            row.update(first_ms=round((first-start)/1e6,2),final_ms=round((last-start)/1e6,2))
        info(str(row))
        return dict(out,names=saved["item_names"],rewritten=saved["rewritten_query"])


def dialogue(live,versions):
    from app.recommendation.cards import load_cards
    screen="华为显示器 B3-241H"
    items={c["name"] for c in load_cards("打印机")}|{screen}
    index={d["pk"]:name for _,name,path in versions if name in items for d in backup(path)}
    require(set(index.values())==items,"catalog")
    check,ask=live.check,live.query

    def sources(row,expected):
        cited=[row["citations"][i-1] for i in indices(row["answer"])]
        return (bool(cited) and all(d.get("source_type")=="milvus" for d in cited)
                and {index.get(evidence_id(d)) for d in cited}==set(expected))

    def needs(row):
        value=re.sub(r"[\s,，]","",row["answer"])
        return all(k in value for k in ("20人","3000页","双面"))

    sid=live.session()
    original="我办公室有20个人，每个月打印3000页。"
    ask(sid,original,"office")
    ask(sid,"需要支持双面打印。","duplex")
    recommendation=ask(sid,"有什么推荐？","recommend")
    names=recommendation["names"]
    check("immediate",needs(recommendation) and len(set(names))==2 and sources(recommendation,names))
    pair=ask(sid,"第二款和第一款有什么区别？","compare")
    check("comparison",len(set(names))==2 and pair["names"]==names[::-1] and sources(pair,names)
          and "node_execute_query_plan" in pair["done_list"])
    askback=ask(sid,"那它支持无线吗？","ambiguous")
    check("ask_without_search",askback["status"]=="needs_clarification" and not askback["citations"]
          and not set(askback["done_list"]) & {"node_execute_query_plan","node_search_embedding"})
    chosen=ask(sid,"第二款","second")
    check("second",len(names)==2 and chosen["names"]==names[1:] and "无线" in chosen["rewritten"]
          and sources(chosen,names[1:]))
    review=ask(sid,"我第一次问了什么？","review")
    check("review",original in review["answer"] and not review["citations"])
    after=live.settled()
    ids={m["document_id"] for m in after}
    check("source",len(ids)==3 and all(live.get("/memories/"+d+"/source")["session_id"]==sid and
                                      live.document(d)==200 for d in ids))
    check("owner_isolation",bool(ids) and all(live.peer.get("/memories/"+d+"/source").status_code==404
                                              for d in ids))
    hits=live.recall("我们办公室有多少人、每月打印多少页、要用什么打印功能？")
    live.checks["recall_count"]=len(ids & hits)
    check("recall_three",len(ids & hits)==3)
    cross=ask(live.session(),"按我之前的要求推荐打印机。","cross")
    used={m["text"] for m in cross["memory_refs"] if m["cited"]}
    check("cross",needs(cross) and len(used)==3 and used=={m["fact_text"] for m in after}
          and len(set(cross["names"]))==2 and sources(cross,cross["names"]))
    volume=[m["document_id"] for m in after if "3000" in m["fact_text"]]
    updated=None
    if len(volume)==1:
        doc=volume[0]
        response=live.http.patch("/memories/"+doc,json={"fact_text":"每个月打印4200页"})
        if response.is_success:
            updated=response.json()["document_id"]
        elif response.status_code not in (409,422):
            response.raise_for_status()
    if updated:
        check("replace",len(live.settled())==3 and live.document(doc)==404 and live.document(updated)==200
              and updated in live.recall("我们每月打印量多少？"))
        changed=ask(live.session(),"我每个月打印多少页？","revised")
        check("only_new","4200" in changed["answer"] and "3000" not in changed["answer"]
              and any(m["cited"] and "4200" in m["text"] for m in changed["memory_refs"]))
        live.http.delete("/memories/"+updated).raise_for_status()
        check("delete",len(live.settled())==2 and live.document(updated)==404
              and not {doc,updated} & live.recall("我每月打印多少页？"))
        forgotten=ask(sid,"我每月打印多少页？","forgotten")
        check("forgotten",not re.search(r"3000|4200",forgotten["answer"]) and not forgotten["memory_refs"])
        retained=ask(live.session(),"我办公室多少人？","preserved")
        check("same_message_preserved","20" in retained["answer"]
              and any("20" in m["text"] and m["cited"] for m in retained["memory_refs"]))
        history=live.messages(sid)
        check("archived",any(m["role"]=="user" and m["text"]==original for m in history)
              and all(not re.search(r"3000|4200",r["text"]) for m in history for r in m.get("memory_refs",[])))
    else:
        check("replace",False)
        live.checks["not_reached"]=["only_new","delete","forgotten","same_message_preserved","archived"]
    ask(live.session(),"我现在在用"+screen+"。","owned")
    owned=[m["document_id"] for m in live.settled() if m["category"]=="owned_item"]
    q="我家那台显示器的底座怎么安装？"
    check("owned_recall",len(owned)==1 and owned[0] in live.recall(q))
    actual=ask(live.session(),q,"device")
    check("device",actual["names"]==[screen] and sources(actual,[screen]) and
          any(m["category"]=="owned_item" and m["cited"] for m in actual["memory_refs"]))
    check("pure_device_scope",not re.search("20个人|3000|4200|双面打印",actual["rewritten"]))


def save_acceptance(path, report):
    """执行完成、清理成功且全部布尔检查通过，才算本次门禁通过。"""
    failures = [name for name, value in report["checks"].items() if value is False]
    passed = report["finished"] and report["cleaned"] and not failures
    result = {**report, "failures": failures, "passed": passed}
    exclusive(path, result)
    info(f"saved {path.name} finished={report['finished']} clean={report['cleaned']} "
         f"checks_failed={len(failures)} passed={passed}")
    return passed


def run(person,profile,versions,code):
    live=Trial(person)
    path=DEST/(profile+"_"+person+"_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    report=dict(app=code,live=digest(Path(__file__)),profile=profile,person=person,versions=len(versions),
                batch=fingerprint(os.environ["ZG_ACCEPT_RUN"]),checks=live.checks,turns=live.turns,
                finished=False,cleaned=False)
    try:
        live.bind()
        if person=="manual":
            report["quality"]=citations(live)
        else:
            dialogue(live,versions)
        times=[r for r in live.turns if r["stream"]]
        report.update(first=stats(r["first_ms"] for r in times),final=stats(r["final_ms"] for r in times))
        require(versions==active() and revision()==code,"no_drift")
        report["finished"]=True
    except Exception as exc:
        frame=traceback.extract_tb(exc.__traceback__)[-1]
        report["error"]=f"{type(exc).__name__} {Path(frame.filename).name}:{frame.lineno}"
        info("live failure "+report["error"])
    finally:
        try:
            live.cleanup()
            report.update(cleaned=live.bound,tasks=getattr(live,"tasks",{}))
        finally:
            live.http.close()
            live.peer.close()
            if live.mongo._client:
                live.mongo._client.close()
            report["sessions"]=len(live.sids)
            passed = save_acceptance(path, report)
    return passed


def main():
    profile=os.environ["RAG_QUERY_PROFILE"]
    require(profile in POLICIES and current_query_tuning()==PROFILES[profile],"effective_profile")
    versions=active()
    code=revision()
    require(code==json.loads((OUT/"blind_ready.json").read_text("utf8"))["app"],"stamp")
    DEST.mkdir(exist_ok=True,parents=True)
    info(f"live start profile={profile} versions={len(versions)}")
    people=("memory",) if os.getenv("ZG_ACCEPT_MEMORY_ONLY")=="1" else ("manual","memory")
    done=[run(person,profile,versions,code) for person in people]
    require(all(done),"live_acceptance_failed")


if __name__=="__main__":
    execute(main)
