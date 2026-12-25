"""汇总预先固定的三次同证据回放。只读取统计与匿名评分，不重新生成答案。"""
from .catalog import ROOT,execute,info
from kb.eval.phase25.common import get,save

BASE=ROOT/"outputs/retrieval_eval"
CONTROL="p28-answer"
FILES=("views_20261219_122855_383145.json","views_20261219_123530_337396.json",
       "views_20261219_123629_117520.json")


def report(files):
    if len(files)!=3 or len(set(files))!=3:
        raise ValueError("three independent executions required")
    runs=[get(BASE/"p29_answer_20261219"/name) for name in files]
    for item in runs:
        if not item["verified"] or item["errors"] or len(item["rows"])!=69:
            raise ValueError("partial replay")
        if any(item[k]!=runs[0][k] for k in ("seal","model","temperature","code","changed")):
            raise ValueError("replay drift")
    result={}
    for arm in ("p29-table","p29-steps"):
        counts=dict(improved=0,regressed=0,unchanged=0)
        series=[]
        for run in runs:
            affected=set(run["changed"][arm])
            group={(r["profile"],r["code"]):r for r in run["rows"]}
            if len(group)!=69:
                raise ValueError("duplicates")
            codes={code for (p,code),r in group.items() if p==CONTROL and type(r.get("strict")) is bool}
            if len(codes)!=16:
                raise ValueError("unexpected positive count")
            pairs=[(group[CONTROL,k]["strict"],group[arm,k]["strict"]) for k in sorted(affected&codes)]
            for a,b in pairs:
                counts["unchanged" if a==b else "improved" if b else "regressed"]+=1
            series.append(dict(n=len(pairs),base=sum(a for a,b in pairs),candidate=sum(b for a,b in pairs)))
        result[arm]=dict(rounds=series,changes=counts,
                         **{k:sum(s[k] for s in series) for k in ("base","candidate","n")})
    return dict(files=list(files),verified=True,summary=result)


def run():
    data=report(FILES)
    save(BASE/"p30_20261219"/"paired_views.json",data)
    info(str(data["summary"]))


if __name__=="__main__":
    execute(run)
