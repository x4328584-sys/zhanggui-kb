"""只对单次临时验收进程的串行日志做汇总，拒绝夹杂个人试用流量。"""
import ast
from collections import Counter
import json
import math
from statistics import median
import re
from pathlib import Path

from .catalog import ROOT, execute, info
from .phase32_live import OUT, require

TAGS = ("node_item_name_confirm", "node_query_plan", "node_search_embedding",
        "node_search_embedding_hyde", "node_web_search_mcp", "node_rerank", "node_answer_output")


def metrics(values):
    data = sorted(values)
    if not data:
        return {"n":0}
    return dict(n=len(data), median_ms=round(median(data),1), p95_ms=round(data[math.ceil(.95*len(data))-1],1))


def parse(lines, reports):
    """按串行报告的执行顺序和 run 字段关联；只保存时间与次数。"""
    events, nodes, spans = [], {}, {}
    for line in lines:
        if " | run=" not in line:
            continue
        key = line.split(" | run=", 1)[1].split(" |",1)[0]
        if "[manual.preview] 配置=p32-combined | 本轮统计=" in line:
            events.append((key,ast.literal_eval(line.split("本轮统计=")[1])))
        if hit:=re.search(r"\[(node_\w+)\] 完成 \| 耗时=([\d.]+)s", line):
            nodes.setdefault(key,[]).append((hit[1],round(1000*float(hit[2]))))
    turns = [(r["suite"],t) for r in reports for t in r["turns"]]
    require(len(turns)==len(events)==len({k for k,_ in events}),"log_alignment")
    for (suite,t),(k,row) in zip(turns,events,strict=True):
        require(("first_visible_ms" in row)==t["stream"],"stream_alignment")
        if not t["stream"]:
            continue
        require(0<=row["first_visible_ms"]<=row["total_ms"]<=t["ms"]+100,"latency_bounds")
        q=spans.setdefault(suite, {})
        q.setdefault("first_visible",[]).append(row["first_visible_ms"])
        q.setdefault("graph",[]).append(row["total_ms"])
        q.setdefault("round_with_reload",[]).append(t["ms"])
        if "model_first_ms" in row:
            q.setdefault("model_first",[]).append(row["model_first_ms"]-row["model_start_ms"])
        for node,duration in nodes.get(k,[]):
            if node in TAGS:
                q.setdefault(node,[]).append(duration)
    return {suite:{k:metrics(v) for k,v in values.items()} for suite,values in spans.items()}


def main():
    import argparse
    cli=argparse.ArgumentParser()
    cli.add_argument("files",nargs="+",type=Path)
    paths=cli.parse_args().files
    reports=[json.loads(p.read_text(encoding="utf8")) for p in paths]
    require(all(r["cleaned"] and r["finished"] for r in reports),"finished_reports")
    require(len({r["app"] for r in reports})==1,"same_code")
    log=ROOT.parent/"memory_assistant_runtime/zhanggui/server.err"
    lines=log.read_text(encoding="utf8",errors="replace").splitlines()
    timings=parse(lines,reports)
    labels=("memory.recall","answer.references","node_query_plan","validate_query_plan","score_pairs")
    alerts=Counter(tag for tag in labels for line in lines
                   if ("| ERROR |" in line or "| WARNING |" in line) and "["+tag+"]" in line)
    data=dict(files=[p.name for p in paths], timings=timings,alerts=alerts)
    out=OUT/("times_"+paths[0].stem+".json")
    with out.open("x", encoding="utf8") as f:
        json.dump(data,f,indent=2,ensure_ascii=False)
    info(f"latency summary {out.name}")


if __name__=="__main__":
    execute(main)
