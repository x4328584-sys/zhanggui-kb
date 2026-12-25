"""只在一次性试用空间跑真实本机 HTTP、MongoDB、Hindsight 与手册回归。"""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from app.customer_memory.api import preview_owner
from app.customer_memory.engine import Engine
from app.query_process.citation_check import indices
from kb.history import MongoHistoryStore
from .catalog import ROOT, active, backup, execute, fingerprint, info
from .phase28_blind import normalize, REF
from .phase29_blind import load_suite

BASE = "http://127.0.0.1:8000"
BANKS = "http://127.0.0.1:8888/v1/default/banks"
OUT = ROOT / "outputs/retrieval_eval/p32_preview_20261219"


def require(ok, code):
    if not ok:
        info(f"check failed {code}")
        raise ValueError(code)


def evidence_id(source):
    value = source["evidence_id"]
    require(source["source_type"] == "milvus" and value.startswith("milvus:"), "local_source")
    return int(value.rsplit(":", 1)[-1])


class Live:
    def __init__(self):
        run = os.environ.get("ZG_P32_TRIAL_RUN")
        require(run and re.fullmatch("[0-9a-f]{32}", run), "test_space_required")
        self.scope = preview_owner(run)
        self.bank = Engine.bank(self.scope)
        self.http = httpx.Client(base_url=BASE, trust_env=False, timeout=145)
        self.mongo = MongoHistoryStore(timeout_ms=8000)
        require(urlsplit(self.mongo._uri).hostname == "127.0.0.1", "encrypted_channel_required")
        self.col = self.mongo._get_collection()
        self.db = self.col.database
        self.sids, self.qids = set(), set()
        self.checks, self.turns = {}, []
        self.bound = False

    def get(self, path, **kw):
        return self.http.get(path, **kw).raise_for_status().json()

    def has_bank(self):
        offset = 0
        while True:
            data = self.get(BANKS, params={"offset":offset,"limit":100})
            if any(b["bank_id"] == self.bank for b in data["banks"]):
                return True
            offset += len(data["banks"])
            if offset >= data["total"]:
                return False
            require(data["banks"],"bank_page")

    def session(self):
        sid = "p32_" + str(uuid4())
        require(not self.col.find_one({"session_id": sid},{"_id": 1}),"new_session")
        self.sids.add(sid)
        return sid

    def bind(self):
        # 先探测新空间，再用不涉及客户记忆的空会话回顾核实服务端实际绑定。
        for col in (self.db.memory_sessions,self.db.memory_records,self.db.memory_tasks):
            require(not col.find_one({"scope":self.scope},{"_id":1}),"unused_test_space")
        require(not self.has_bank(), "unused_bank")
        for path in ("/query.html", "/p32.html"):
            require(self.http.get(path).status_code==200,"page")
        require(self.http.get("/p32.html").headers.get("X-ZG-Check")==
                sha256(self.scope.encode()).hexdigest(),"matching_temporary_server")
        require(self.http.get("/p32.html",headers={"Origin":"http://other.test"}).status_code==403,"same_origin")
        require(self.http.get("/internal/embedding/info").status_code==403,"callback_auth")
        require(self.get("/p32/memories")["total"]==0,"empty_trial")
        sid = self.session()
        self.query(sid,"我第一次问了什么？","empty",stream=False)
        self.bound = True

    def check(self, name, ok):
        self.checks[name] = bool(ok)
        info(f"{name}={self.checks[name]}")

    def messages(self, sid):
        require(sid in self.sids, "session_not_owned")
        return self.get("/history/"+sid)["items"]

    def query(self, sid, text, tag, *, stream=True):
        require(sid in self.sids and (self.bound or tag=="empty"), "session_guard")
        start = monotonic()
        resp = self.http.post("/query",json={"session_id":sid,"query":text,"is_stream":stream})
        require(resp.status_code==(202 if stream else 200),f"{tag}_post_{resp.status_code}")
        result = resp.json()
        qid = result["query_id"]
        self.qids.add(qid)
        events, parts = [], []
        if stream:
            event = ""
            with self.http.stream("GET","/stream/"+sid,params={"query_id":qid}) as sse:
                sse.raise_for_status()
                for line in sse.iter_lines():
                    if line.startswith("event:"):
                        event=line[6:].strip()
                    if not line.startswith("data:"):
                        continue
                    data=json.loads(line[5:])
                    require(data.get("query_id")==qid and data.get("session_id")==sid, "frame_scope")
                    if event=="delta":
                        parts.append(data["text"])
                    if event=="final":
                        events.append(data)
            require(len(events)==1, "single_final")
            result = events[0]
            require(parts and "".join(parts)==result["answer"],tag+"_stream")
        require(result.get("status") in ("completed","needs_clarification")
                and result["history_persisted"] and result["history_assistant_saved"],tag+"_complete")
        require(self.db.memory_sessions.find_one({"_id":sid,"scope":self.scope},{"_id":1}),"trial_binding")
        saved, = (m for m in self.messages(sid) if m["query_id"]==qid and m["role"]=="assistant")
        require(saved["text"]==result["answer"] and saved["citations"]==result["citations"]
                and saved.get("memory_refs",[])==result.get("memory_refs",[]), tag+"_reloaded")
        answer = result["answer"]
        refs = result.get("memory_refs", [])
        marked=indices(answer)
        mem = set(re.findall(r"\[(M\d+)\]",answer))
        require(all(1<=i<=len(result["citations"]) for i in marked) and
                mem=={r["marker"] for r in refs if r["cited"]},tag+"_markers")
        row = dict(tag=tag,stream=stream,status=result["status"],sources=len(result["citations"]),
                   marked=len(marked), memory_refs=len(refs), memory_cited=len(mem),
                   items=len(saved["item_names"]), reloaded=True, ms=round(1000*(monotonic()-start)))
        info(str(row))
        self.turns.append(row)
        return dict(result, names=saved["item_names"], rewritten=saved["rewritten_query"])

    def settled(self, seconds=180):
        start, next_log = monotonic(), 0
        while monotonic()-start<seconds:
            state = self.get("/p32/memories",params={"size":50})
            require(not state["failed"], "worker_failed")
            waiting = sum(state[k] for k in ("waiting","running","pending"))
            if not waiting:
                # 独立核查父任务与子任务。避免提取恰好在面板查询中间结束。
                q = {"scope":self.scope}
                if not (self.db.memory_tasks.find_one({**q,"status":{"$ne":"done"}},{"_id":1}) or
                        self.db.memory_records.find_one({**q,"memory_outbox.pending":True},{"_id":1}) or
                        self.col.find_one({"memory_scope":self.scope,"memory_outbox.pending":True},{"_id":1})):
                    return self.get("/p32/memories",params={"size":50})["items"]
            if monotonic() >= next_log:
                info(f"queue waiting={waiting} records={state['total']}")
                next_log=monotonic()+15
            sleep(.8)
        raise TimeoutError("worker")

    def recall(self, question):
        # 直接请求与正式 Engine 同样的 Hindsight 路径。此处没有任何账本补全。
        data = self.http.post(BANKS+"/"+self.bank+"/memories/recall",timeout=4,
                    json={"query":question,"types":["world","experience"],"budget":"low",
                          "max_tokens":900}).raise_for_status().json()
        return {h.get("document_id") or (h.get("metadata") or {}).get("document_id") for h in data["results"]}

    def document(self, doc):
        require(re.fullmatch("[0-9a-f]{64}",doc),"document_id")
        return self.http.get(BANKS+"/"+self.bank+"/documents/"+doc).status_code

    def cleanup(self):
        if not self.bound:
            return
        self.settled()
        scope = {"scope":self.scope}
        sids = {x["_id"] for x in self.db.memory_sessions.find(scope,{"_id":1})}
        require(sids and sids<=self.sids,"only_test_sessions")
        for sid in sids:
            require(set(self.col.distinct("query_id",{"session_id":sid}))<=self.qids,"only_test_turns")
        done = list(self.db.memory_tasks.find(scope,{"operation":1,"attempts":1,"status":1}))
        require(all(t["status"]=="done" for t in done),"outbox_drained")
        self.tasks = {op:sum(t["operation"]==op for t in done) for op in ("extract","retain","delete")}
        self.tasks["retries"] = sum(t["attempts"]-1 for t in done)
        # 仅运行时随机生成的专属空间。普通账户和长期试用空间均无法作为入参。
        if self.has_bank():
            self.http.delete(BANKS+"/"+self.bank).raise_for_status()
        require(not self.has_bank(),"bank_removed")
        self.col.delete_many({"session_id":{"$in":list(sids)},"query_id":{"$in":list(self.qids)}})
        for coll in (self.db.memory_tasks,self.db.memory_records,self.db.memory_sessions):
            coll.delete_many(scope)
            require(not coll.count_documents(scope),"mongo_removed")
        require(not self.col.count_documents({"session_id":{"$in":list(sids)}}),"history_removed")
        info("temporary bank, test sessions, tasks and records removed")


def cited_models(out, index):
    cited = indices(out["answer"])
    return {index.get(evidence_id(out["citations"][i-1])) for i in cited}


def conversation(live, versions):
    from app.recommendation.cards import load_cards
    model="华为显示器 B3-241H"
    catalog_names = {c["name"] for c in load_cards("打印机")} | {model}
    index = {d["pk"]:name for _,name,path in versions if name in catalog_names for d in backup(path)}
    require(set(index.values())==catalog_names,"active_catalog")
    check, query = live.check, live.query
    sid = live.session()
    original = "我办公室有20个人，每个月打印3000页。"
    query(sid,original,"office")
    query(sid,"需要支持双面打印。","duplex")
    rec = query(sid,"有什么推荐？","recommend")
    names = rec["names"]
    def needs(row):
        text = re.sub(r"[\s,，]","",row["answer"])
        return all(term in text for term in ("20人","3000页","双面"))
    check("immediate",needs(rec) and len(set(names))==2 and cited_models(rec,index)==set(names))
    if len(names)==2:
        comp = query(sid,"第二款和第一款有什么区别？","compare")
        check("comparison",comp["names"]==names[::-1] and cited_models(comp,index)==set(names)
              and "node_execute_query_plan" in comp["done_list"])
        clarify = query(sid,"那它支持无线吗？","ambiguous")
        check("ask_without_search",clarify["status"]=="needs_clarification" and not clarify["citations"]
              and not set(clarify["done_list"]) & {"node_execute_query_plan","node_search_embedding"})
        select = query(sid,"第二款","second")
        check("second",select["names"]==names[1:] and "无线" in select["rewritten"]
              and cited_models(select,index)=={names[1]})
    after = live.settled()
    check("source",len(after)==3 and all(live.get("/p32/memories/"+m["document_id"]+"/source")["session_id"]==sid
                                         and live.document(m["document_id"])==200 for m in after))
    check("owner_isolation",bool(after) and all(live.http.get("/memories/"+m["document_id"]+"/source").status_code==404
                                              for m in after))
    ids = {m["document_id"] for m in after}
    hits = live.recall("我们办公室有多少人、每月打印多少页、要用什么打印功能？")
    live.checks["recall_count"]=len(ids & hits)
    check("recall_three",len(ids & hits)==3)
    cross = query(live.session(),"按我之前的要求推荐打印机。","cross")
    used = {ref["text"] for ref in cross["memory_refs"] if ref["cited"]}
    check("cross",needs(cross) and len(used)==3 and used=={m["fact_text"] for m in after}
          and len(set(cross["names"]))==2 and cited_models(cross,index)==set(cross["names"]))
    for n, (text,reverse) in enumerate((("第一款跟第二款有什么区别？",False),
                                       ("第二款和第一款有什么区别？",True)),1):
        other=live.session()
        pair=query(other,"按我之前的要求推荐打印机。","recommend_repeat"+str(n),stream=False)
        actual=query(other,text,"comparison_repeat"+str(n),stream=n==2)
        expected=pair["names"][::-1] if reverse else pair["names"]
        check("comparison_repeat"+str(n),len(set(expected))==2 and actual["names"]==expected
              and cited_models(actual,index)==set(expected) and "node_execute_query_plan" in actual["done_list"])
    volume = [m["document_id"] for m in after if "3000" in m["fact_text"]]
    if len(volume)==1:
        doc = volume[0]
        replacement = live.http.patch("/p32/memories/"+doc,json={"fact_text":"每个月打印4200页"}).raise_for_status().json()["document_id"]
        current = live.settled()
        check("replace",len(current)==3 and live.document(doc)==404 and live.document(replacement)==200
              and replacement in live.recall("我们每月打印量多少？"))
        revised = query(live.session(),"我每个月打印多少页？","revised")
        check("only_new","4200" in revised["answer"] and "3000" not in revised["answer"]
              and any(m["cited"] and "4200" in m["text"] for m in revised["memory_refs"]))
        live.http.delete("/p32/memories/"+replacement).raise_for_status()
        rest = live.settled()
        check("delete",len(rest)==2 and live.document(replacement)==404
              and not {doc,replacement} & live.recall("我每月打印多少页？"))
        forgotten=query(sid,"我每月打印多少页？","original_after_forget")
        check("forgotten",not re.search(r"3000|4200",forgotten["answer"]) and not forgotten["memory_refs"])
        remembered=query(live.session(),"我办公室多少人？","preserved")
        check("same_message_preserved","20" in remembered["answer"] and
              any("20" in m["text"] and m["cited"] for m in remembered["memory_refs"]))
        archived=live.messages(sid)
        check("archived",any(m["role"]=="user" and m["text"]==original for m in archived)
              and all(not re.search("3000|4200",r["text"]) for m in archived for r in m.get("memory_refs",[])))
    else:
        check("replace",False)
    query(live.session(),"我现在在用"+model+"。","owned")
    docs = [m["document_id"] for m in live.settled() if m["category"]=="owned_item"]
    q = "我家那台显示器的底座怎么安装？"
    check("owned_recall",len(docs)==1 and docs[0] in live.recall(q))
    owned = query(live.session(),q,"device")
    check("device",owned["names"]==[model] and cited_models(owned,index)=={model} and
          any(m["category"]=="owned_item" and m["cited"] for m in owned["memory_refs"]))
    check("pure_device_scope", not re.search("20个人|3000|4200|双面打印",owned["rewritten"]))


def citations(live):
    """HTTP 只提供公开来源 ID。按发布备份核对每个编号所属型号及必需来源覆盖。"""
    from .phase28_blind import GAP
    _, cases, catalog = load_suite()
    refs = {row["pk"]:row for chunks in catalog.values() for row in chunks.values()}
    checks = []
    for case in cases:
        row = live.query(live.session(),case["query"],case["id"])
        # 保留网页候选的原位，绝不把网页或其后的错位角标算作手册依据。
        ids = [None if s.get("source_type")=="web" else evidence_id(s) for s in row["citations"]]
        expected = set(case["items"])
        marked = {ids[k-1] for k in indices(row["answer"])}
        targets = {r["pk"] for r in case["gold"]}
        bound = all(k in refs and refs[k]["item_name"] in expected for k in ids if k is not None)
        scoped = set(row["names"])==expected and bound and row["status"]=="completed"
        body = normalize(REF.sub("",row["answer"]))
        details = dict(case=case["id"], scoped=scoped, recognized=bound,
                       web_candidates=ids.count(None), web_used=None in marked)
        if targets:
            details.update(complete=targets<=set(ids), cited=targets<=marked,
                           key_phrases=all(re.search(p,body) for p in case["checks"]))
            details["passed"]=all(details[k] for k in ("complete","cited","key_phrases","scoped")) and None not in marked
        else:
            for name in expected:
                body = body.replace(normalize(name),"")
            body = re.sub(r"[a-z][0-9]+[-‐‑–][0-9]+h","",body)
            details["gap"]=bool(GAP.search(body)) and not re.search(case["forbidden"],body)
            details["passed"]=scoped and details["gap"] and None not in marked
        checks.append(details)
    positive = [r for r in checks if "cited" in r]
    negative = [r for r in checks if "gap" in r]
    live.check("no_customer_facts",not live.settled() and not live.has_bank())
    summary = {k:sum(r[k] for r in positive) for k in ("complete","cited","key_phrases","passed")}
    summary.update(positive=len(positive),negative=len(negative),negative_pass=sum(r["passed"] for r in negative),
                   scoped=sum(r["scoped"] for r in checks),web_used=sum(r["web_used"] for r in checks),
                   web_candidates=sum(r["web_candidates"] for r in checks))
    info(str(summary))
    return dict(cases=checks,summary=summary)


def main():
    import argparse
    from .phase32_integration import stamp
    cli = argparse.ArgumentParser()
    cli.add_argument("suite",choices=("conversation","citations"))
    suite = cli.parse_args().suite
    before = active()
    code = stamp()
    live = Live()
    path = OUT / (suite+"_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    OUT.mkdir(exist_ok=True,parents=True)
    report = dict(suite=suite, app=code, index=fingerprint([(v,n) for v,n,_ in before]),
                  versions=len(before), checks=live.checks, turns=live.turns, finished=False, cleaned=False)
    try:
        live.bind()
        if suite=="conversation":
            conversation(live,before)
        else:
            report["quality"] = citations(live)
        require(before==active() and code==stamp(),"no_drift")
        report["finished"]=True
    finally:
        try:
            live.cleanup()
            report.update(cleaned=live.bound, tasks=live.tasks if live.bound else {})
        finally:
            live.http.close()
            if live.mongo._client:
                live.mongo._client.close()
            report["sessions"]=len(live.sids)
            report["failures"]=[k for k,v in live.checks.items() if v is False]
            with path.open("x",encoding="utf8") as file:
                json.dump(report,file,ensure_ascii=False,indent=2)
            info(f"saved {path.name}")
    require(not report["failures"],"checks")


if __name__=="__main__":
    execute(main)
