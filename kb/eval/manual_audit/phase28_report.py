"""离线复核全流程结果。所有结论供审核，绝不自动切换服务配置。"""
import argparse
from hashlib import sha256
from pathlib import Path

from kb.eval.phase25.common import get, save
from .catalog import execute, fingerprint, info
from .phase28_blind import SUITE, SEAL
from .phase28_run import BASE, NEW, COMBINED, PROFILES, aggregate, version_stamp


def review(blind, dev, safety, fixed):
    """记录需复核的差异。两份不同题集各自统计，不合并命中率。"""
    reasons = []
    for name,values in (("blind",blind),("dev",dev)):
        candidate = values[COMBINED]
        if any(candidate.get(k) for k in ("errors","wrong","invalid","source_mismatch","neighbor_errors")):
            reasons.append(name+"_execution_or_source")
        if candidate.get("forbidden_value"):
            reasons.append(name+"_numeric_risk")
        for key in ("strict","complete","gap_without_value"):
            if candidate[key]<values[BASE][key]:
                reasons.append(name+"_"+key+"_below_default")
    if safety[COMBINED]!=5:
        reasons.append("memory_or_scope")
    if fixed["p28-answer"]["strict"]<fixed[NEW]["strict"]:
        reasons.append("fixed_answer_below_p27")
    return reasons


def compare_fixed(report):
    if not report["verified"] or report.get("errors") or len(report["rows"])!=46:
        raise ValueError("固定证据回放不完整")
    result = {}
    groups = []
    for p in (NEW,"p28-answer"):
        rows = [r for r in report["rows"] if r["profile"]==p]
        groups.append({r["code"] for r in rows})
        single = [r for r in rows if "+" not in r["code"]]
        multi = [r for r in rows if "+" in r["code"]]
        if len(single)!=20 or len(multi)!=3 or len(groups[-1])!=23:
            raise ValueError("回放分组缺失或重复")
        row = {k:sum(r.get(k,0) for r in single) for k in
               ("strict","all_sources_cited","key_phrases","gap_without_value","invalid_marker")}
        row.update(multi_cited=sum(r["all_items_cited"] for r in multi),
                   multi_neighbor_counts=[r["neighbors"] for r in sorted(multi,key=lambda v:v["code"])],
                   judge_valid=sum("judge" in r for r in rows),
                   judge_errors=sum("judge_error" in r for r in rows))
        result[p] = row
    if groups[0]!=groups[1]:
        raise ValueError("两组回放题号不同")
    return result


def verify(path,fixed_path):
    run = get(path)
    if not all(run.get(k) for k in ("finished","stable","unchanged","routing","bank_deleted","recall_probe")):
        raise RuntimeError("验收、环境或清理未完成")
    blind = get(path.with_name("blind_"+path.name))
    if not (version_stamp()==run["candidate_stamp"]==blind["candidate_stamp"]
            and run["blind_hash"]==blind["blind_hash"]==sha256(SUITE.read_bytes()).hexdigest()
            and fingerprint(get(SUITE))==SEAL):
        raise ValueError("封存摘要不符")
    if aggregate(run["rows"],20)!=run["dev"] or len(run["safety"])!=15:
        raise ValueError("旧题或设备结果缺失")
    for p in PROFILES:
        r = blind["profiles"][p]
        if (r["n"],r["positive"],r["negative"])!=(20,16,4):
            raise ValueError("盲测计数异常")
        checks = [q for q in run["safety"] if q["profile"]==p]
        if ({v["code"] for v in checks} != {"M1","F1","M2","M3","X1"}
                or sum(v["passed"] for v in checks)!=run["safety_passed"][p]):
            raise ValueError("设备验证计数异常")
    fixed = compare_fixed(get(fixed_path))
    reasons = review(blind["profiles"],run["dev"],run["safety_passed"],fixed)
    return dict(verified=True,default_profile=BASE,automatic_switch=False,
                issues=reasons,dev=run["dev"],blind=blind["profiles"],
                memory=run["safety_passed"],fixed=fixed,run=path.name,fixed_run=fixed_path.name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("gpu",type=Path)
    parser.add_argument("fixed",type=Path)
    args = parser.parse_args()
    result = verify(args.gpu,args.fixed)
    output = args.gpu.with_name("summary_"+args.gpu.name)
    save(output,result)
    info(f"verified report={output.name} issues={len(result['issues'])}")


if __name__=="__main__":
    execute(main)
