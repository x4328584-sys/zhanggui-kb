"""P29/05 仅用旧题冻结记录与已发布备份。无推理、网络、用户数据或在线配置修改。"""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from unittest.mock import patch

from app.query_process import manual_context as ctx
from app.query_process.agent.nodes import node_answer_output as answer
from app.query_process.tuning import use_query_profile
from kb.eval.manual_audit.catalog import ROOT, active, backup, execute, fingerprint, info, manifest
from kb.eval.manual_audit.compare import labels
from kb.eval.manual_audit.probe import SEAL
from kb.eval.manual_audit.validation import LOCK, NEW, pack
from kb.eval.manual_audit.validate_answers import restore
from kb.eval.phase25.answers import developer_cases, references
from kb.eval.retrieval_data import source_key

BASE = ROOT / "outputs/retrieval_eval"
AUDIT, OLD = BASE/"chunk_audit_20261215", BASE/"p27_20261215"
OUT = BASE/"p29_diag_20261219"
SOURCES = {
    AUDIT/"retrieval.json":"c7269a7b570cf372de2f060d4b2966967657801dc1a5b680303f6e39600c7455",
    OLD/"independent.json":"1e5c2477739f61abace975fac3e669ec0a4c8d5b0b0fa75c4f99620a83c2d887",
    OLD/"context_checks.json":"924b0f7f8ae8b6afdccdec61aec73a6ea91969d162b748322c6dd7b42ea73b22",
}
TOC = {"目录","索引","插图目录","表格目录"}
PAGE = re.compile(r"(?:\.{3,}|…{2,}|·{3,}|．{3,})\s*\d{1,4}(?!\d)")
LIMIT, SINGLE = answer.MAX_CONTEXT_CHARS, answer.MAX_DOC_CHARS


def read_frozen(path):
    data = path.read_bytes()
    if sha256(data).hexdigest()!=SOURCES[path]:
        raise ValueError("冻结记录已变化")
    return json.loads(data)


def classify(doc):
    """标题状态互斥。明确目录标签和正文中疑似目录样式分别报告。"""
    path = doc["metadata"].get("headings",[])
    labels = [re.sub(r"\s+","",v) for v in path]
    text = doc["text"]
    toc_leaf = bool(labels and labels[-1] in TOC)
    pattern = len(PAGE.findall(text))>=3
    if not path:
        state = "heading_missing"
    elif path[-1] in text:
        state = "leaf_in_text"
    elif doc.get("section_path"):
        state = "leaf_appended"
    else:
        state = "leaf_not_shown"
    return Counter({"chunks":1,state:1,
                    "toc_leaf":int(toc_leaf),
                    "toc_any":int(any(v in TOC for v in labels)),
                    "toc_body_pattern":int(pattern),
                    "toc_both":int(toc_leaf and pattern)})


def statistics(docs):
    out = Counter()
    for doc in docs:
        out.update(classify(doc))
    return out


def make_index(docs):
    index = defaultdict(list)
    for doc in docs:
        if key := ctx._key(doc):
            index[key[:-1],doc["metadata"]["index"]].append(doc)
    return index


def local_fetch(index, wanted):
    hits = []
    for key,positions in wanted.items():
        for i in positions:
            hits.extend(d for d in index.get((key[:-1],i),[]) if ctx._key(d)==key)
    if len(hits)>20:
        raise ValueError("回放邻片超过上限")
    return hits


def edge_reason(a,b):
    """使用正式连续性函数判定。未连接时仅报告可观测的结构差异。"""
    if ctx._join(a,b):
        return "added"
    if any(d["metadata"].get("parent_source_chunk_id") for d in (a,b)):
        return "repair_not_consecutive"
    if re.search(r"</table>\s*$",a["text"],re.I) and re.match(r"\s*(?:续表\s*)?<table\b",b["text"],re.I):
        return "table_unmatched"
    left,right = ctx._steps(a["text"]),ctx._steps(b["text"])
    if not left or not right:
        return "no_step_pair"
    return "step_style" if left[-1][0]!=right[0][0] else "step_number"


def trace(primary,index,budget=LIMIT,single=SINGLE):
    """逐种子、逐方向复现实际守卫，输出可与正式节点交叉核对的 ID 顺序。"""
    seen = {d["pk"] for d in primary}
    result = [d["pk"] for d in primary]
    remain = budget - sum(len(d["text"]) for d in primary)
    start_budget = remain
    seeds,edges = Counter(),Counter()
    attempts = []
    for d in primary:
        key = ctx._key(d)
        if not key:
            reason = "no_locator"
        elif len(primary)>=10:
            reason = "initial_cap"
        elif start_budget<=0:
            reason = "initial_budget"
        elif d.get("context_truncated"):
            reason = "truncated"
        elif classify(d)["toc_any"]:
            reason = "toc_path"
        elif not ctx._can_expand(d):
            reason = "no_signal"
        else:
            reason = "eligible"
        seeds[reason]+=1
        if reason!="eligible":
            continue
        for step in (-1,1):
            options = index.get((key[:-1],d["metadata"]["index"]+step),[])
            same = [neighbor for neighbor in options if ctx._key(neighbor)==key]
            if not options:
                why = "no_adjacent_index"
            elif not same:
                why = "different_section"
            elif len(same)>1:
                why = "ambiguous"
            else:
                n = same[0]
                if n["pk"] in seen:
                    why = "already_selected"
                elif len(result)>=10:
                    why = "cap"
                elif len(n["text"])>single:
                    why = "single_limit"
                elif len(n["text"])>remain:
                    why = "remaining_budget"
                else:
                    why = edge_reason(d,n) if step>0 else edge_reason(n,d)
                    if why=="added":
                        result.append(n["pk"])
                        seen.add(n["pk"])
                        remain -= len(n["text"])
            edges[why]+=1
            attempts.extend((n["pk"],why) for n in options)
    return result,seeds,edges,attempts


def diagnose(primary, index, gold):
    expected, seeds,edges,attempts = trace(primary,index)
    with patch.object(ctx,"_fetch",side_effect=lambda wanted:local_fetch(index,wanted)):
        real = ctx.expand_documents(primary,LIMIT,SINGLE)
    if [d["pk"] for d in real]!=expected or len(set(expected))!=len(expected):
        raise ValueError("与正式补片结果不一致")
    primary_ids = {d["pk"] for d in primary}
    missing = gold-set(expected)
    reasons = Counter()
    for pk in missing:
        why = sorted(set(reason for k,reason in attempts if k==pk))
        reasons["+".join(why) if why else "not_attempted"]+=1
    return real,dict(seeds=seeds,edges=edges,gold_missing=reasons,
                     gold_added=len((gold-primary_ids)&set(expected)),
                     gold_before=len(gold&primary_ids),gold_n=len(gold),
                     primary=statistics(primary),final=statistics(real),
                     added=len(real)-len(primary))


def missing_positions(primary, final, pool, gold, docs):
    """同一缺失锚点分别看初始池与一跳可达性。只读金标，不把金标传入候选生成。"""
    stages,distances = Counter(),Counter()
    for pk in gold-{d["pk"] for d in final}:
        stages["in_pool_not_kept" if pk in pool else "outside_pool"]+=1
        key = ctx._key(docs[pk])
        same_file = [d for d in primary if key and ctx._key(d) and ctx._key(d)[:-1]==key[:-1]]
        adjacent = [d for d in same_file if abs(
            d["metadata"]["index"]-docs[pk]["metadata"]["index"])==1]
        if not primary:
            why = "no_seed"
        elif not key:
            why = "missing_locator"
        elif not same_file:
            why = "no_seed_in_file"
        elif not adjacent:
            why = "outside_one_hop"
        elif not any(ctx._key(d)==key for d in adjacent):
            why = "cross_section"
        elif not any(ctx._can_expand(d) for d in adjacent if ctx._key(d)==key):
            why = "adjacent_not_eligible"
        else:
            why = "adjacent_guard"
        distances[why]+=1
    return stages,distances


def toc_ranks(rows,gold):
    return [{"rank":i,"gold":d["pk"] in gold,"chars":len(d["text"]),
             "table":bool(ctx.TABLE.search(d["text"])),"page_pattern":bool(stat["toc_body_pattern"])}
            for i,d in enumerate(rows,1) if (stat:=classify(d))["toc_leaf"]]


def catalog():
    before = active()
    frozen = json.loads((AUDIT/"summary.json").read_text("utf8"))["manifests"]
    if len(before)!=81 or {v for v,_,_ in before}!=set(frozen):
        raise RuntimeError("目录版本变化")
    src,docs,lookup,manuals = {},{},{},[]
    for number,(v,name,path) in enumerate(before,1):
        chunks = backup(path)
        if manifest(chunks)!=frozen[v] or any(c["item_name"]!=name or c["import_version"]!=v for c in chunks):
            raise ValueError("备份校验失败")
        local = {c["pk"]:c for c in chunks}
        if set(local)&src.keys() or len(local)!=len(chunks):
            raise ValueError("主键冲突")
        src.update(local)
        material = restore([dict(pk=key,score=.5) for key in local],local,NEW,"offline")
        for d in material:
            key = source_key(d)
            lookup[key] = d["pk"] if key not in lookup else None
            docs[d["pk"]] = d
        hist = statistics(material)
        sections = defaultdict(list)
        for d in material:
            if ident := ctx._key(d):
                sections[ident].append(d)
        following = [d for group in sections.values() for d in
                     sorted(group,key=lambda x:x["metadata"]["index"])[1:]]
        manuals.append(dict(ordinal=number,version=v,body=hist,following=statistics(following),
            raw_path_missing=sum(not c.get("heading_path") for c in chunks),
            no_heading=hist["heading_missing"]==len(material)))
        if number%20==0 or number==len(before):
            info(f"checked backups={number}/{len(before)} chunks={len(src)}")
    return before,frozen,src,docs,lookup,manuals


def records(src,lookup,frozen):
    saved = read_frozen(OLD/"context_checks.json")
    for group,filename,signature,report in (
            ("dev24","cases.json",SEAL,AUDIT/"retrieval.json"),
            ("p27_20","independent_p27.json",LOCK,OLD/"independent.json")):
        suite = json.loads(Path(__file__).with_name(filename).read_text("utf8"))
        data = read_frozen(report)
        if (fingerprint(suite)!=signature or data["seal"]!=signature
                or suite["snapshot"]!=fingerprint(frozen) or not data.get("verified",True)):
            raise ValueError("题集摘要错误")
        for i,(case,row) in enumerate(zip(suite["cases"],data["results"],strict=True)):
            if row["id"]!=case["id"]:
                raise ValueError("题号不一致")
            if group=="dev24":
                context = [int(h["pk"]) for h in row["context"]]
                if context!=list(map(int,row["kept"])) or saved[group][i]["id"]!=case["id"]:
                    raise ValueError("历史选片变化")
                prior = saved[group][i][NEW]
            else:
                prior = row[NEW]
                context = [int(h["pk"]) for h in prior["kept"]]
            pool = list(map(int,row["pool"]))
            if any(src[k]["import_version"]!=case["version"] for k in pool+context):
                raise ValueError("历史版本已变更")
            gold = set(labels(case,{k:c for k,c in src.items() if c["import_version"]==case["version"]}))
            yield group,case["id"],pool,context,gold,prior,case
    refs,_ = references()
    for case,record in zip(developer_cases(),saved["legacy50"],strict=True):
        if case["id"]!=record["id"]:
            raise ValueError("旧题号变化")
        row = refs[case["id"]]
        pool,context,gold = [[lookup[source_key(d)] for d in rows] for rows in (
            row["rrf"]["ranking"],row["rerank"]["ranking"],case["evidence"])]
        if None in pool+context+gold:
            raise ValueError("旧题来源无法定位")
        yield "legacy50",case["id"],pool,context,set(gold),record[NEW],None


def totals(rows):
    def sums(field):
        values = Counter()
        for row in rows:
            values.update(row[field])
        return values
    result = {k:sums(k) for k in ("pool","primary","final","seeds","edges","gold_missing",
                                   "missing_stage","missing_distance")}
    for k in ("pool","primary","final"):
        for feature in ("toc_leaf","toc_any","toc_body_pattern","toc_both","heading_missing"):
            result[k][feature+"_cases"] = sum(r[k].get(feature,0)>0 for r in rows)
    result.update(cases=len(rows),added=sum(r["added"] for r in rows),
        expanded_cases=sum(bool(r["added"]) for r in rows),
        empty=sum(not r["primary"]["chunks"] for r in rows),
        no_eligible=sum(bool(r["primary"]["chunks"]) and not r["seeds"]["eligible"] for r in rows),
        eligible_no_add=sum(bool(r["seeds"]["eligible"]) and not r["added"] for r in rows),
        gold_before=sum(r["gold_before"] for r in rows),gold_added=sum(r["gold_added"] for r in rows),
        gold_n=sum(r["gold_n"] for r in rows),
        complete_before=sum(bool(r["gold_n"]) and r["gold_before"]==r["gold_n"] for r in rows),
        complete_after=sum(bool(r["gold_n"]) and not r["gold_missing"] for r in rows),
        positives=sum(bool(r["gold_n"]) for r in rows),
        positive_no_expansion=sum(bool(r["gold_n"]) and not r["added"] for r in rows),
        complete_no_expansion=sum(bool(r["gold_n"]) and not r["added"] and not r["gold_missing"]
                                  for r in rows),
        gained_cases=sum(r["gold_before"]<r["gold_n"] and not r["gold_missing"] for r in rows),
        added_gold_cases=sum(r["gold_added"]>0 for r in rows),
        missing_with_toc=sum(bool(r["gold_missing"]) and r["final"]["toc_leaf"]>0 for r in rows))
    return result


def run():
    before,frozen,src,docs,lookup,manuals = catalog()
    index = make_index(docs.values())
    rows = []
    with use_query_profile(NEW):
        for group,code,pool,ids,gold,prior,case in records(src,lookup,frozen):
            if not set(ids)<=set(pool):
                raise ValueError("原始保留超出池")
            primary = answer._select_primary_documents(dict(original_query="历史单问题",rewritten_query="历史单问题",
                reranked_docs=[docs[k] for k in ids],item_names=[]))
            result,row = diagnose(primary,index,gold)
            if case:
                check = pack(result,case,src)
            else:
                check = dict(count=len(result),titles=sum(bool(d.get("section_path")) for d in result),
                             complete=(not row["gold_missing"]) if gold else None)
            if any(prior[k]!=v for k,v in check.items()):
                raise ValueError("未复现历史结果")
            if len(rows)%20==19:
                info(f"matched cases={len(rows)+1}/94")
            stage,distance = missing_positions(primary,result,pool,gold,docs)
            raw = [docs[k] for k in pool]
            toc = {key:toc_ranks(at,gold) for key,at in
                   (("pool",raw),("primary",primary),("final",result))}
            rows.append(dict(group=group,code=code,pool=statistics(raw),toc_ranks=toc,
                             missing_stage=stage,missing_distance=distance,**row))
    if len(rows)!=94 or active()!=before:
        raise RuntimeError("题数或版本漂移")
    body,following=Counter(),Counter()
    for m in manuals:
        body.update(m["body"])
        following.update(m["following"])
    summary = dict(versions=len(manuals),no_heading_manuals=sum(m["no_heading"] for m in manuals),
        raw_path_missing=sum(m["raw_path_missing"] for m in manuals),
        body=body,following=following,groups={g:totals([r for r in rows if r["group"]==g])
            for g in ("dev24","p27_20","legacy50")},overall=totals(rows))
    OUT.mkdir(parents=True,exist_ok=True)
    for name,result in (("cases",rows),("manuals",manuals),("summary",summary)):
        path=OUT/(name+".json")
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
        tmp.replace(path)
    info(f"matched replay={len(rows)} output={OUT.name}")


if __name__=="__main__":
    execute(run)
