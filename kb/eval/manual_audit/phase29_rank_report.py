"""无模型、无数据库的重排实验汇总。按题和原始来源双记账。"""
from collections import Counter
import csv
import json

from kb.eval.manual_audit.phase29_rank import OUT, PROFILES, VIEWS, diag, rank, write


def hits(row, name, stage="final"):
    return set(row["gold"]) & set(row[name][stage])


def complete(row, name, stage="final"):
    return bool(row["gold"]) and len(hits(row, name, stage)) == len(row["gold"])


def summary(rows, name):
    missed = Counter()
    for row in rows:
        final = set(row[name]["final"])
        by_key = {d["pk"]:d for d in row[name].get("trace", [])}
        for pk in set(row["gold"]) - final:
            if pk not in row["pool"]:
                why = "outside_pool"
            elif name == "history":
                why = "in_pool_not_kept"
            else:
                why = by_key[pk]["reason"]
                if why == "kept":
                    why = "context"
            missed[why] += 1
    return dict(changed=sum(d["changed"] for row in rows for d in row[name].get("trace", [])),
        changed_cases=sum(any(d["changed"] for d in r[name].get("trace", [])) for r in rows),
        negative_nonempty=sum(not r["gold"] and bool(r[name]["final"]) for r in rows),
        missed=missed,
        **{key:dict(count=sum(len(r[name][key]) for r in rows),
                    gold=sum(len(hits(r,name,key)) for r in rows),
                    complete=sum(complete(r,name,key) for r in rows),
                    seven=sum(len(set(r["seven"]) & hits(r,name,key)) for r in rows))
           for key in ("kept","primary","final")})


def delta(rows, source, target):
    fields = {}
    for stage in ("kept", "final"):
        changes = Counter(dict(same_order=0, same_set=0, gained=0, lost=0, cases_gained=0, cases_lost=0,
                               seven_gained=0, seven_lost=0))
        details = []
        for row in rows:
            a, b = row[source][stage], row[target][stage]
            gain = hits(row,target,stage) - hits(row,source,stage)
            loss = hits(row,source,stage) - hits(row,target,stage)
            p = complete(row,source,stage)
            q = complete(row,target,stage)
            changes.update(dict(same_order=(a==b), same_set=(set(a)==set(b)), gained=len(gain), lost=len(loss),
                                cases_gained=q and not p, cases_lost=p and not q,
                                seven_gained=len(gain & set(row["seven"])),
                                seven_lost=len(loss & set(row["seven"]))))
            if a!=b:
                details.append(dict(group=row["group"], code=row["code"], gained=sorted(gain), lost=sorted(loss),
                                    complete_delta=int(q)-int(p)))
        fields[stage] = dict(**changes, net=changes["gained"]-changes["lost"],
                             cases_net=changes["cases_gained"]-changes["cases_lost"], differences=details)
    return fields


def metrics(rows):
    return dict(count=len(rows), positives=sum(bool(r["gold"]) for r in rows),
                gold=sum(len(r["gold"]) for r in rows), pool=sum(len(r["pool"]) for r in rows),
                arms={v:summary(rows,v) for v in ("history", *VIEWS)},
                changes={a+"_to_"+b:delta(rows,a,b) for a,b in
                         (("history","raw"),("raw","leaf"),("raw","path2"),("leaf","path2"))})


def without_windows(trace):
    """固定已用型号约束，去除窗口提分。保留同分时的池内顺序。"""
    ordered = sorted((t for t in trace if t["constrained_rank"] is not None),
                     key=lambda t: (-t["base_score"], t["pool_rank"]))
    ranked = [dict(doc=dict(pk=t["pk"]),score=t["base_score"]) for t in ordered]
    policy = PROFILES["p29-raw"]
    kept = [x["doc"]["pk"] for x in rank.dynamic_top_k(ranked, policy=policy)]
    result = {}
    for pos, candidate in enumerate(ordered,1):
        if candidate["base_score"] < policy.min_relevance:
            why = "floor"
        elif candidate["pk"] in kept:
            why = "kept"
        elif pos > policy.local_cap:
            why = "cap"
        else:
            why = "score_drop"
        result[candidate["pk"]] = (pos,why)
    return kept, result


def seven(rows):
    table = []
    for row in rows:
        for pk in row["seven"]:
            kept, base = without_windows(row["raw"]["trace"])
            pos, why = base.get(pk, (None, "constraint"))
            item = dict(group=row["group"], code=row["code"], pk=pk, pool_rank=row["pool"].index(pk)+1,
                        no_window_rank=pos, no_window_reason=why, no_window_matches=kept==row["history"]["kept"])
            for view in VIEWS:
                arm = row[view]
                t = next(x for x in arm["trace"] if x["pk"]==pk)
                for key in ("rank","constrained_rank","score","reason","changed","base_score","final_rank"):
                    item[view+"_"+key] = t[key]
                for key in ("stop","gap","last_score"):
                    item[view+"_"+key] = arm["cut"][key]
                item[view+"_route"] = ("direct" if pk in arm["primary"] else
                                      "neighbor" if pk in arm["final"] else "missing")
            table.append(item)
    return table


def run():
    rows = json.loads((OUT / "cases.json").read_text("utf8"))
    result = metrics(rows)
    result["without_window_order_matches"] = sum(
        without_windows(row["raw"]["trace"])[0] == row["history"]["kept"] for row in rows)
    result["groups"] = {g:metrics([r for r in rows if r["group"]==g])
                        for g in sorted({r["group"] for r in rows})}
    table = seven(rows)
    prev = result["arms"]["history"]
    if (len(table),result["count"],result["positives"],result["pool"],result["gold"],
        prev["final"]["gold"],prev["final"]["complete"]) != (7,94,86,752,110,96,74):
        raise RuntimeError("对照基准发生变化")
    write("summary",result)
    with (OUT/"seven.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    diag.info(f"summary rows={len(rows)} targets={len(table)} output={OUT.name}")


if __name__ == "__main__":
    diag.execute(run)
