"""P33 旧题只作回归。保持题集密封，日志与结果均不输出题目、答案、编号或原始行。"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
import os
from pathlib import Path

from .catalog import active, backup, execute, info
from .phase30_holdout import digest
from .phase30_independent import exclusive
from .phase33_blind import load_suite
from .phase33_compare import OUT, count_web, measure, revision, summarize
from .phase33_continuation import TimedGraph

ARMS = ("p32-combined", "p33-subject")
DEST = OUT.parent / "p34_release"


def equivalent():
    """新措辞，已知手册，独立于旧题的开发探针。两款单品和跨品类双商品。"""
    screen, laptop = "华为显示器 B3-242H", "HUAWEI MateBook B5-440"
    specs = [
        ("simple",screen+" 如何恢复出厂设置？",[(screen,27,"向上短按")],["向上","恢复出厂设置"]),
        ("simple",screen+" 亮度怎么设置？",[(screen,18,"五向遥杆")],["向上","亮度"]),
        ("simple",screen+" 对比度怎么设置？",[(screen,20,"对比度")],["对比度",r"0.{1,4}100"]),
        ("steps",screen+" 我打算重置设置，怎么进菜单，自己调整过的内容还在吗？",
         [(screen,27,"个性化设置")],["向上",r"删除|清除|丢失|不保留"]),
        ("single",laptop+" 摄像头打开时，指示灯是什么颜色？",
         [(laptop,7,"白色常亮")],["白色"]),
        ("single",laptop+" 接上鼠标后还可以设置触摸板是否启用吗？",
         [(laptop,14,"连接鼠标时")],["鼠标","触摸板"]),
        ("compound",laptop+" 键盘背光用哪个键调，没印图标也能开吗？",
         [(laptop,9,"无图标")],["f3",r"不支持|无法|不能"]),
        ("compound",laptop+" 怎么用手指开机并解锁，隐藏的摄像头怎么收起来？",
         [(laptop,7,"隐藏式摄像头")],["指纹",r"按.{0,8}按钮|按.{0,6}摄像头"]),
        ("pair",screen+" 的亮度怎么调，"+laptop+" 的屏幕亮度又怎么通过快捷键调高？",
         [(screen,18,"向上短按"),(laptop,9,"增强屏幕亮度")],["向上","f2"]),
        ("pair",laptop+" 和 "+screen+" 分别怎么降低屏幕亮度？",
         [(laptop,9,"降低屏幕亮度"),(screen,18,"向上短按")],["向上","f1"]),
    ]
    versions=active()
    catalog={}
    gold={}
    for v,n,path in versions:
        if n in (screen,laptop):
            rows=backup(path)
            catalog[v]={r["pk"]:r for r in rows}
            for r in rows:
                gold[n,r["index"]]=(v,r)
    cases=[]
    for kind,q,keys,checks in specs:
        targets=[]
        for name,index,term in keys:
            v,row=gold[name,index]
            if term not in row["content"]:
                raise ValueError("探针锚点变化")
            targets.append(dict(version=v,pk=row["pk"],terms=[term]))
        cases.append(dict(kind=kind,query=q,items=list(dict.fromkeys(n for n,_,_ in keys)),
                          gold=targets,checks=checks,setup=[]))
    return versions,cases,catalog


def reason(row):
    if row["asked"]:
        return "asked"
    if row["wrong_scope"] or not row["split"]:
        return "scope_or_split"
    if not row["source_valid"] or row["invalid_marker"]:
        return "source_or_marker"
    if not row["positive"]:
        return "gap"
    for key in ("complete","cited","key_phrases"):
        if not row[key]:
            return key
    return "other"


class Trace(TimedGraph):
    """一条会话一个观察器，铺垫也算在快速确认触发范围内。"""
    def __init__(self,graph):
        super().__init__(graph)
        self.turns=[]

    async def ainvoke(self,state,*,context):
        from app.query_process.manual_metrics import current, observe
        if current.get() is None:
            with observe("setup") as meter:
                result=await super().ainvoke(state,context=context)
        else:
            meter=current.get()
            result=await super().ainvoke(state,context=context)
        flag=bool(meter.values.get("subject_exact") or meter.values.get("subject_followup"))
        self.turns.append((flag,tuple(result.get("item_names") or []),result.get("rewritten_query")))
        return result


async def run(suite):
    from kb.query_process.main_graph import build_query_graph
    from kb.milvus_client import milvus_client
    from app.query_process.tuning import PROFILES
    from dataclasses import replace
    if replace(PROFILES[ARMS[0]],fast_subject=True)!=PROFILES[ARMS[1]]:
        raise ValueError("不是单变量")
    versions,cases,catalog=equivalent() if suite=="equivalent" else load_suite()
    if suite=="followup":
        cases=[c for c in cases if c["kind"]=="followup"]
    app=revision()
    rows={p:[] for p in ARMS}
    groups={}
    trace_delta=Counter()
    changed=Counter()
    model=build_query_graph()
    DEST.mkdir(exist_ok=True,parents=True)
    info(f"subject {suite} n={len(cases)} paired quality only")
    async def arm(profile,case):
        trace=Trace(model)
        row=await measure(trace,profile,case,catalog,False)
        if row["web_calls"] or row["web_used"] or row["hyde_deferred"]:
            raise RuntimeError("unexpected branch")
        return row,trace.turns
    try:
        with count_web():
            for i,c in enumerate(cases,1):
                order=ARMS if i%2 else ARMS[::-1]
                both=await asyncio.gather(*(arm(p,c) for p in order))
                (base,src),(trial,dst)=both if i%2 else both[::-1]
                if any(t[0] for t in src):
                    raise RuntimeError("control shortcut")
                route="direct" if any(t[0] for t in dst) else "regular"
                group=groups.setdefault(route,{p:[] for p in ARMS})
                for p,r in zip(ARMS,(base,trial)):
                    group[p].append(r)
                    rows[p].append(r)
                diff="scope" if src[-1][1]!=dst[-1][1] else "rewrite" if src[-1][2]!=dst[-1][2] else "same"
                trace_delta[route+"."+diff]+=1
                if base["passed"]!=trial["passed"]:
                    direction="loss" if base["passed"] else "gain"
                    changed[".".join((route,direction,c["kind"],diff,reason(trial if base["passed"] else base)))]+=1
                if i%4==0 or i==len(cases):
                    info(f"subject paired {i}/{len(cases)}")
        if app!=revision() or versions!=active():
            raise RuntimeError("版本变化")
        dest=DEST/("subject_"+suite+"_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
        def quality(data):
            return {p:{k:v for k,v in r.items() if k not in ("first","total","paired_saving_ms")}
                    for p,r in summarize(data).items()}
        exclusive(dest,dict(suite=suite,app=app,tool=digest(Path(__file__)),paired_width=2,
                summary=quality(rows),by_route={r:quality(g) for r,g in groups.items()},
                differences=dict(trace_delta),changes=dict(changed)))
        info(f"subject saved {dest.name}")
    finally:
        milvus_client.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("suite",choices=("regression","equivalent","followup"))
    args=parser.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0", TQDM_DISABLE="1")
    asyncio.run(run(args.suite))


if __name__=="__main__":
    execute(main)
