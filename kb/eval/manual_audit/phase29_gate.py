"""P29 独立汇总。所有触发线只报告建议，不执行建库、修改服务或上线。"""
from hashlib import sha256
from pathlib import Path
from .catalog import ROOT
from kb.eval.phase25.common import get

LAB = ROOT/"outputs/retrieval_eval"
OUT = LAB/"p29_gate_20261219"
RANK = LAB/"p29_rank_20261219"/"cases.json"
RECALL = OUT/"outside_verified.json"
BASE, RAW, PATH = "p26-subject","p29-test-raw","p29-test-path2"
ARMS = (BASE,RAW,PATH)


def stamp():
    """冻结评测所用策略、正式节点、脚本和试卷，不包含配置凭证。"""
    source = Path(__file__).parent
    files = {p for group in ("app/query_process","kb/query_process","app/lm")
             for p in (ROOT/group).rglob("*.py")}
    files.update(source/name for name in ("phase29_gate.py","phase29_combined.py","phase29_blind.py",
                 "phase29_blind.json","phase28_run.py","gpu_preview.py","phase29_outside.py",
                 "phase29_rank.py","phase29_diag.py"))
    files.update((RANK,RECALL,ROOT/"docs/P29第二批实验准入.md"))
    return sha256(b"".join(p.relative_to(ROOT).as_posix().encode()+b"\0"+p.read_bytes()+b"\0"
                            for p in sorted(files))).hexdigest()


def fixed():
    rows=get(RANK)
    if len(rows)!=94 or len({(r["group"],r["code"]) for r in rows})!=94:
        raise ValueError("wrong frozen pool")
    seven=[]
    for r in rows:
        if set(r["seven"])!=(set(r["gold"])-set(r["history"]["final"])) & set(r["pool"]):
            raise ValueError("pool cohort changed")
        seven.extend((k in r["raw"]["final"],k in r["path2"]["final"]) for k in r["seven"])
    other=get(RECALL)
    if (len(seven)!=7 or not other["verified"] or len(other["rows"])!=7 or
            len({(r["group"],r["code"],r["index"]) for r in other["rows"]})!=7):
        raise ValueError("incomplete diagnostic")
    from .phase29_outside import qualify
    evidence=[qualify(r) for r in other["rows"]]
    return dict(raw_rescued=sum(a for a,b in seven),path2_vs_history=sum(b for a,b in seven),
                title_increment=sum(b and not a for a,b in seven),
                both_missed=sum(r["stage"]=="both_missed" for r in other["rows"]),
                upper=sum(r["missing_heading_upper"] for r in evidence),
                recipe=sum(r["vector_recipe_candidate"] for r in evidence),
                reproduced=sum(r["same_pool"] and r["same_head"] for r in other["rows"]))


def decision(diag,arms,flags):
    """不合并旧题、新题、结构诊断的分母。丢失信息不足时明确保留现状。"""
    for name in ARMS:
        a=arms[name]
        if (a["n"],a["positive"],a["negative"])!=(20,16,4):
            raise ValueError("wrong holdout size")
    raw,path=arms[RAW],arms[PATH]
    clean=all(not a["errors"] and not a["neighbor_errors"] for a in arms.values())
    positive=(clean and path["complete"]>raw["complete"] and path["strict"]>=raw["strict"]
              and path["gap_without_value"]>=raw["gap_without_value"]
              and all(path[k]<=raw[k] for k in ("wrong","invalid","source_mismatch","forbidden_value")))
    failed=path["positive"]-path["strict"]
    structural=path["confirmed_structure"]
    if not 0<=structural<=failed:
        raise ValueError("inconsistent structural failures")
    checks={
        "A":(diag["title_increment"]>=5 and positive and diag["upper"]<=2),
        "B":diag["recipe"]>=4,
        "C":(clean and flags["table_kv"] and flags["adjacent_steps"]
             and failed>0 and structural*2>failed)}
    recommendations=[name for name,value in checks.items() if value]
    return dict(triggered=checks,blind_title_gain=positive,strict_misses=failed,
                confirmed_structural=structural,needed_for_C=(failed//2+1 if failed else None),
                recommendation=recommendations[0] if len(recommendations)==1 else "hold",
                auto_deploy=False,auto_index=False)
