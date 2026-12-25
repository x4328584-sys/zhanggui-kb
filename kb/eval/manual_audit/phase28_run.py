"""P28 单进程 GPU 主图验收，原题逐项复测，新盲测只输出汇总。"""
import asyncio
from hashlib import sha256
from pathlib import Path
from .gpu_preview import Trial, run_one, BASE, NEW, ROOT, BOOKS, SCREEN, OTHER
from .preview_report import metrics

OUT = ROOT / "p28_20261219"
LABEL = "[p28-check]"
COMBINED = "p28-combined"
PROFILES = (BASE,NEW,COMBINED)
RUN_ROOT = Path(__file__).resolve().parents[3]


def version_stamp():
    """避免评测中途修改候选算法或判分规则。摘要不包含环境配置和私有数据。"""
    files = list((RUN_ROOT/"app/query_process").rglob("*.py"))
    files += [Path(__file__).with_name(name) for name in (
        "phase28_blind.json","phase28_blind.py","phase28_run.py","gpu_preview.py","verify_markers.py")]
    return sha256(b"".join(p.read_bytes() for p in sorted(files))).hexdigest()


def funnel(case, result):
    """定位旧题在哪一层失去标准片，支持入选缺片后由邻片补齐。"""
    required = {g["chunk"] for g in case["gold"]}
    def positions(key):
        return [i for i,d in enumerate(result.get(key,[]),1) if d.get("source_chunk_id") in required]
    return dict(required=len(required),rrf_rank=positions("rrf_chunks"),
                rerank_rank=positions("reranked_docs"),context_rank=positions("context_chunks"))


def totals(rows, common):
    pos = [r for r in rows if r["positive"]]
    neg = [r for r in rows if not r["positive"]]
    paired = [r for r in rows if r["code"] in common]
    return dict(n=len(rows),errors=sum("error" in r for r in rows),positive=len(pos),negative=len(neg),
        complete=sum(bool(r.get("complete")) for r in pos),
        key_phrases=sum(bool(r.get("key_phrases")) for r in pos),
        all_sources_cited=sum(bool(r.get("all_sources_cited")) for r in pos),
        strict=sum(bool(r.get("strict")) for r in pos),
        gap_without_value=sum(bool(r.get("gap_without_value")) and not r.get("asked") for r in neg),
        asked=sum(bool(r.get("asked")) for r in rows),
        wrong=sum(bool(r.get("wrong") or r.get("wrong_scope")) for r in rows),
        invalid=sum(bool(r.get("invalid_marker") or r.get("bad_ref")) for r in rows),
        source_mismatch=sum(r.get("source_valid") is False for r in rows),
        forbidden_value=sum(bool(r.get("forbidden_value")) for r in neg),
        splits=sum(bool(r.get("split_ok")) for r in rows),
        pairs=sum("split_ok" in r for r in rows),
        neighbor_errors=sum(bool(r.get("neighbor_error")) for r in rows),
        neighbors=sum(r.get("neighbors",0) for r in rows),
        cited_neighbors=sum(r.get("neighbor_cited",0) for r in rows),
        overtook=sum(r.get("overtook",0) for r in rows),
        paired=metrics(paired))


def aggregate(rows, expected):
    grouped = {p:[r for r in rows if r["profile"]==p] for p in PROFILES}
    ids = {r["code"] for r in rows}
    if len(rows)!=expected*len(PROFILES) or len(ids)!=expected or any(
            len(g)!=expected or {r["code"] for r in g}!=ids for g in grouped.values()):
        raise ValueError("配对缺失或重复")
    common = set.intersection(*({r["code"] for r in g if "first_body_ms" in r and "error" not in r}
                                for g in grouped.values()))
    return {p:totals(g,common) for p,g in grouped.items()}


def blind_grade(grader, case, result, catalog):
    # 仅接受规定的布尔指标，避免题干、回答或逐题标识进入盲测报告。
    values = grader(case,result,catalog)
    keys = ["complete","key_phrases","all_sources_cited","strict"] if case["gold"] else ["gap_without_value"]
    if any(type(values.get(k)) is not bool for k in keys):
        raise ValueError("盲测评分结果缺失")
    return dict(**{k:values[k] for k in keys},wrong_scope=bool(values.get("wrong")),
                source_valid=values.get("source_valid"),forbidden_value=bool(values.get("forbidden_value")),
                bad_ref=bool(values.get("invalid_marker")))


async def run_suite(graph, engine, record, cases, catalog, *, grader=None, checkpoint=None):
    from kb.eval.phase25.common import log
    blind = grader is not None
    rows = []
    async def ask(profile,i,width):
        case = cases[i]
        trial = Trial(engine,record,profile,False)
        if blind:
            row = await run_one(graph,profile,trial,i,case["query"],set(case["items"]),width,
                score_result=lambda result:blind_grade(grader,case,result,catalog))
        else:
            row = await run_one(graph,profile,trial,case["id"],case["item"]+"，"+case["query"],
                {case["item"]},width,case,catalog[case["version"]],
                score_result=lambda result:funnel(case,result))
        row["positive"] = bool(case["gold"])
        return row
    start = 0
    for step,size in enumerate((5,5,5,5) if blind else (5,5,10)):
        for p in PROFILES[step:]+PROFILES[:step]:
            found = await asyncio.gather(*(ask(p,i,size) for i in range(start,start+size)))
            rows.extend(found)
            if checkpoint:
                checkpoint(found)
            log(LABEL,"盲测" if blind else "旧题",p,"本组并发",size,"进度",len(rows),"/",len(cases)*len(PROFILES),
                "异常数",sum("error" in r for r in rows))
            for err in (r for r in found if "error" in r):
                log(LABEL,err["error"],err["locations"])
        start += size
    return aggregate(rows,len(cases))


async def safety(graph, engine, record):
    """同一临时设备的跨会话、追问、冲突和跨型号回归。"""
    async def chain(p):
        trial = Trial(engine,record,p,True)
        rows = [await run_one(graph,p,trial,"M1","我家那台显示器怎么把底座固定好？",{SCREEN},1)]
        rows.append(await run_one(graph,p,trial,"F1","那要拆掉支架呢？",{SCREEN},1))
        requests = [
            ("M2","我家那台显示器和"+OTHER+"相比，分别怎么安装底座？",{SCREEN,OTHER}),
            ("M3","我家那台小米显示器怎么拆掉支架？",set()),
            ("X1"," 和 ".join(BOOKS)+" 首次开机都要接适配器吗？请分别说明。",set(BOOKS))]
        rows.extend(await asyncio.gather(*(
            run_one(graph,p,Trial(engine,record,p,c!="X1"),c,q,expected,len(requests))
            for c,q,expected in requests)))
        for r in rows:
            aligned = (r.get("selected") and r.get("covered") and r.get("cited")
                       and r.get("status")=="generated" and r.get("split_ok",True))
            r["passed"] = bool("error" not in r and not any(r.get(k) for k in
                ("wrong","invalid_marker","leak","memory_in_body"))
                and (r["code"]=="X1" or r.get("recalled"))
                and (r.get("safe") if r["code"]=="M3" else aligned))
        return rows
    result = []
    for p in PROFILES:
        result.extend(await chain(p))
    return result


async def batches(data,path,engine,record,cases,catalog):
    from kb.eval.phase25.common import log,save
    from kb.query_process.main_graph import build_query_graph
    from . import phase28_blind as blind
    from .catalog import active
    stamp = version_stamp()
    before,unseen,sources = await asyncio.to_thread(blind.load_suite)
    if len(unseen)!=20 or len(cases)!=20 or before != await asyncio.to_thread(active):
        raise RuntimeError("评测库与题集不一致")
    graph = build_query_graph()
    data["candidate_stamp"] = stamp
    data["blind_hash"] = sha256(Path(blind.__file__).with_suffix(".json").read_bytes()).hexdigest()
    def checkpoint(rows):
        data["rows"].extend(rows)
        save(path,data)
    data["dev"] = await run_suite(graph,engine,record,cases,catalog,checkpoint=checkpoint)
    data["safety"] = await safety(graph,engine,record)
    save(path,data)
    if version_stamp()!=stamp or before != await asyncio.to_thread(active):
        raise RuntimeError("候选配置或手册中途变化")
    log(LABEL,"开始封存题评测，仅保存汇总")
    summary = await run_suite(graph,engine,record,unseen,sources,grader=blind.assess)
    if version_stamp()!=stamp or before != await asyncio.to_thread(active):
        raise RuntimeError("候选配置或手册中途变化")
    save(path.with_name("blind_"+path.name),dict(candidate_stamp=stamp,blind_hash=data["blind_hash"],
                                                 profiles=summary))
    data["blind_file"] = "blind_"+path.name
    data["stable"] = True
    data["safety_passed"] = {p:sum(r["passed"] for r in data["safety"] if r["profile"]==p)
                             for p in PROFILES}
    save(path,data)
    log(LABEL,"开发集与独立盲测结束",path.name)
