"""配对主图结果。原专项题仅计首轮，重复负载保留用于观察延迟和波动。"""
import argparse
import json
from math import ceil
from pathlib import Path
from statistics import mean, median

from .gpu_preview import BASE, NEW


def stats(xs):
    if not xs:
        return {"n":0}
    return dict(n=len(xs), mean=round(mean(xs),2), p50=round(median(xs),2),
                p95=sorted(xs)[ceil(.95*len(xs))-1], maximum=max(xs))


def metrics(rows):
    keys = ("first_visible_ms", "model_first_ms", "first_body_ms", "total_ms", "chars",
            "prompt_tokens", "completion_tokens", "neighbor_ms")
    out = {k:stats([r[k] for r in rows if k in r]) for k in keys}
    out["api_first_ms"] = stats([r["model_first_ms"]-r["model_start_ms"] for r in rows
                                  if "model_first_ms" in r])
    return out


def summarize(data):
    if not data.get("finished") or not data.get("bank_deleted") or not data.get("unchanged"):
        raise ValueError("验收或清理未完成")
    groups = {p:{} for p in (BASE, NEW)}
    for row in data["rows"]:
        key = row["code"],row["concurrency"]
        group = groups[row["profile"]]
        if key in group:
            raise ValueError("同一负载的题目重复")
        group[key] = row
    if len(groups[BASE])!=35 or groups[BASE].keys()!=groups[NEW].keys():
        raise ValueError("配对不全")
    matches = [k for k in groups[BASE] if all("first_body_ms" in g[k] and "error" not in g[k]
                                             for g in groups.values())]
    result = {"paired_generated":len(matches)}
    for p,group in groups.items():
        rows = list(group.values())
        first = {}
        for r in rows:
            first.setdefault(r["code"],r)
        ids = [c["id"] for c in json.loads(Path(__file__).with_name(
            "independent_p27.json").read_text(encoding="utf8"))["cases"] if c["gold"]]
        counts = {k:sum(r.get(k,0) for r in rows) for k in (
            "asked","wrong","leak","memory_in_body","invalid_marker","fallback","neighbor_error",
            "neighbors","neighbor_cited","windows","raised","overtook","question","hyde")}
        counts.update(errors=sum("error" in r for r in rows),calls=len(rows),
                      generated=sum("first_body_ms" in r for r in rows))
        tests = {k:[c for c in ids if not first[c].get(k)] for k in (
            "complete","key_phrases","all_sources_cited","strict")}
        tests["gap_without_value"] = [c for c in first if c.startswith("U")
                                      and not first[c].get("gap_without_value")]
        paired = [group[k] for k in matches]
        result[p] = dict(counts=counts,missed=tests,
            memory=sum(bool(r.get("recalled")) for r in rows if r["code"].startswith(("M","F"))),
            guarded=sum(bool(r.get("safe")) for r in rows),
            pairs=sum(bool(r.get("split_ok") and r.get("covered") and r.get("cited")) for r in rows),
            all_paired=metrics(paired),
            by_width={str(w):metrics([r for r in paired if r["concurrency"]==w]) for w in (1,5,10)},
            comparisons=metrics([r for r in paired if r["code"] in ("M2","X1")]),
            with_neighbors=[r["code"] for r in rows if r.get("neighbors")],
            overtook=[r["code"] for r in rows if r.get("overtook")])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("input",type=Path)
    path = parser.parse_args().input
    out = path.with_name("paired_"+path.name)
    summary = summarize(json.loads(path.read_text(encoding="utf8")))
    out.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print("paired",summary["paired_generated"],out.name)
