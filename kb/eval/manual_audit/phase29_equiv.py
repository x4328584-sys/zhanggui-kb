"""P29 已公开旧题的只读等价证据复核，原始标签和分数不变。"""
from functools import lru_cache
from pathlib import Path
import json
import re

from .catalog import ROOT, active, backup, execute, fingerprint, info, manifest, source_key
from .compare import canonical, labels, measure
from .features import heading

LAB = ROOT / "outputs/retrieval_eval"
OUT = LAB / "p29_equiv_20261219"
HERE = Path(__file__).parent
REVIEW = "19e09d47c7340ee2f5ab436bc2ad4bb8d8403290bc41fb06354b106ebcba3425"
SEALS = {"independent_p27.json":"7128a65fdee235946b82a642fd7bbbdcad3040372f9d6973e39fe2c9e286f68a",
         "cases.json":"098a034330fa7877b21c994c24ca58fcc1b57dd048883d7fb1a74ef4c4714b0f"}


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


@lru_cache(maxsize=1)
def decisions():
    sheet = read(Path(__file__).with_suffix(".json"))
    if fingerprint(sheet) != REVIEW:
        raise ValueError("审核表摘要不匹配")
    return sheet["decisions"]


def same_manual(a,b):
    return source_key(a)==source_key(b) and a.get("source_file_sha256")==b.get("source_file_sha256")


@lru_cache(maxsize=1)
def fixture_hashes():
    known = set()
    for filename,digest in SEALS.items():
        suite = read(HERE/filename)
        if fingerprint(suite)!=digest:
            raise ValueError("原题集漂移")
        known.update(fingerprint(c) for c in suite["cases"])
    return known


def groups(case, source, *, audit=False):
    """每个标注点对应一个 any_of 组。全锚点命中仅构成候选，自动扩充禁止。"""
    groups_out = []
    for pk,g in labels(case,source).items():
        original = source[pk]
        if original["item_name"]!=case["item"] or original["import_version"]!=case["version"]:
            raise ValueError("标准片越界")
        key = f"{case['id']}/{g['idx']}"
        rules = decisions().get(key,[])
        reviewed = {}
        for rule in rules:
            for n in rule.get("any_of",[])+rule.get("reject",[]):
                if n in reviewed or n==g["idx"] or not rule["why"]:
                    raise ValueError("审核项重复")
                reviewed[n] = rule
        options = {pk:g}
        scanned = []
        for alt,d in source.items():
            if alt==pk or not same_manual(original,d):
                continue
            idx = d["index"]
            if not audit and idx not in reviewed:
                continue
            text = canonical(d["content"])
            if not all(canonical(t) in text for t in g["terms"]):
                continue
            scanned.append(idx)
            if idx not in reviewed or scanned.count(idx)!=1:
                raise ValueError("需重新人工复核")
            rule = reviewed[idx]
            if idx in rule.get("any_of",[]):
                terms = g["terms"] + rule["requires"]
                if not all(canonical(t) in text for t in terms) or (
                        g["heading"] and g["heading"] not in heading(d)):
                    raise ValueError("替代条件不完整")
                options[alt] = dict(g,terms=terms,idx=idx,chunk=d["source_chunk_id"])
        if set(scanned) != set(reviewed):
            raise ValueError("审核来源缺失")
        groups_out.append((key,options,sorted(scanned)))
    return groups_out


def score(values,source,gs,cited=None):
    """原始和补充分开计，允许同一片承载多点，但每个点都要满足完整条件。"""
    covered, original, cited_ok = [], [], []
    for _,options,_ in gs:
        hits = {pk for pk,g in options.items() if pk in values and
                measure(values,source,{pk:g})["complete"]}
        original.append(next(iter(options)) in hits)
        covered.append(bool(hits))
        if cited is not None:
            cited_ok.append(bool(hits & cited))
    return dict(original_complete=bool(gs) and all(original),
                equiv_complete=bool(gs) and all(covered),
                extra_points=sum(covered)-sum(original),
                equiv_all_sources_cited=bool(cited_ok) and all(cited_ok) if cited is not None else None)


def assess(case,result,catalog):
    """原题在新一轮主图完成后可调用。仅输出计数和标志。"""
    if fingerprint(case) not in fixture_hashes():
        raise ValueError("等价组不适用该题")
    if not case["gold"]:
        return {}
    source = catalog.get(case["version"],catalog)
    gs = groups(case,source)
    docs = result.get("context_chunks",[])
    values = {}
    refs = {int(i) for i in re.findall(r"\[(\d{1,6})\]",result.get("answer",""))}
    for d in docs:
        row = source.get(d.get("pk"))
        if (not row or d["pk"] in values or not d.get("text","").strip()
                or any(row[k]!=d.get(k) for k in ("item_name","import_version","source_chunk_id"))
                or not row["content"].strip().startswith(d["text"])):
            raise ValueError("回传证据与原始版本不符")
        values[d["pk"]] = d.get("section_path","")+"\n"+d["text"]
    cited = {docs[i-1]["pk"] for i in refs} if all(1<=i<=len(docs) for i in refs) else set()
    metrics = score(values,source,gs,cited)
    from .verify_markers import CHECKS,assess as markers
    if case["id"] in CHECKS:
        metrics["equiv_strict"] = bool(metrics["equiv_all_sources_cited"] and markers(case,result)["key_phrases"])
    return metrics


def context(row,source):
    """只复核总长度与标题数量能准确还原的旧记录。无法确认的截短样本单列。"""
    from app.query_process.manual_context import project_metadata
    values = {}
    count = 0
    for raw in row["ids"]:
        pk = int(raw)
        d = source[pk]
        body = d["content"].strip()
        path = project_metadata(d).get("headings",[])
        if row["titles"] and path and path[-1] not in body:
            title = " > ".join(path)
            if len(title)<=min(512,8000-len(body)):
                body = title+"\n"+body
                count += 1
        values[pk] = body
    if count!=row["titles"] or sum(map(len,values.values()))-count!=row["chars"]:
        return None
    return values


def audit_gpu(gs):
    """仅使用原 20 题的漏斗名次。历史记录未保存上下文主键时禁止虚构替代片命中。"""
    path = LAB/"p28_20261219/gpu_20261219_114500_953027.json"
    old = read(path)
    if not old["finished"] or not old["unchanged"]:
        raise ValueError("历史主图运行无效")
    profiles = {}
    for profile in ("p26-subject","p27-manual","p28-combined"):
        rows = [r for r in old["rows"] if r["profile"]==profile and r["positive"]]
        if len(rows)!=16 or len(set(r["code"] for r in rows))!=16:
            raise ValueError("历史主图原正例不完整")
        missed,unknown = [],[]
        for r in rows:
            if r.get("error") or r["complete"]:
                continue
            applicable = [g for g in gs if g["id"]==r["code"]]
            if len(applicable)!=r["required"]:
                raise ValueError("主图标注点不一致")
            # 仅记录目标片的名次，没有非目标片的主键或正文，不能把近似答案当作引用。
            (unknown if any(len(g["any_of"])>1 for g in applicable) else missed).append(r["code"])
        target = next(r for r in rows if r["code"]=="C3")
        profiles[profile]=dict(original_complete=sum(r["complete"] for r in rows),
            unresolved_candidates=unknown,missing_under_reviewed_groups=missed,
            c3={k:target[k] for k in ("rrf_rank","rerank_rank","context_rank")})
    return dict(record=path.name,profiles=profiles)


def audit_all():
    stamps = read(LAB/"chunk_audit_20261215/summary.json")["manifests"]
    before = active()
    files = {v:p for v,_,p in before}
    if set(files)!=set(stamps):
        raise ValueError("目录变化")
    historical = read(LAB/"p27_20261215/independent.json")
    if not historical["verified"] or historical["seal"]!=SEALS["independent_p27.json"]:
        raise ValueError("回放来源失配")
    sources = [historical["results"],read(LAB/"p27_20261215/context_checks.json")["dev24"]]
    out = {"review":REVIEW,"groups":[],"sets":{}}
    checked = set()
    for (filename,digest),source_rows in zip(SEALS.items(),sources,strict=True):
        suite = read(HERE/filename)
        if fingerprint(suite)!=digest or suite["snapshot"]!=fingerprint(stamps):
            raise ValueError("题集摘要变化")
        dataset = {}
        cases = [c for c in suite["cases"] if c["gold"]]
        dataset["positives"] = len(cases)
        out["sets"][filename] = dataset
        records = {r["id"]:r for r in source_rows}
        by_v = {}
        for c in cases:
            v = c["version"]
            if v not in by_v:
                cs = backup(files[v])
                if manifest(cs)!=stamps[v]:
                    raise ValueError("备份漂移")
                by_v[v] = {d["pk"]:d for d in cs}
            source = by_v[v]
            gs = groups(c,source,audit=True)
            for key,options,scanned in gs:
                if scanned:
                    checked.add(key)
                out["groups"].append(dict(key=key,id=c["id"],version=v,scanned=scanned,
                    any_of=[dict(pk=str(pk),index=g["idx"],chunk=g["chunk"]) for pk,g in options.items()]))
            for p in ("p26-subject","p27-manual"):
                hist = records[c["id"]][p]
                t = dataset.setdefault(p,dict(original=0,equiv=0,recovered=[],unverified=[],
                    missing=[],partial_gain=[],rows=[]))
                values = context(hist,source)
                if values is None:
                    t["unverified"].append(c["id"])
                    continue
                result = score(values,source,gs)
                if result["original_complete"]!=hist["complete"]:
                    raise ValueError("原评分无法复现")
                t["original"]+=int(result["original_complete"])
                t["equiv"]+=int(result["equiv_complete"])
                t["rows"].append({"id":c["id"],**result})
                if not result["equiv_complete"]:
                    t["missing"].append(c["id"])
                if result["extra_points"]:
                    t["recovered" if result["equiv_complete"] else "partial_gain"].append(c["id"])
                    t["rows"][-1]["supporting_indices"] = [[source[pk]["index"] for pk,g in options.items()
                        if pk in values and measure(values,source,{pk:g})["complete"]] for _,options,_ in gs]
            if c["id"]=="C3":
                out["c3_cpu"] = {str(d["index"]): dict(
                    pool_rank=records["C3"]["pool"].index(str(pk))+1
                        if str(pk) in records["C3"]["pool"] else None,
                    in_context={p:str(pk) in records["C3"][p]["ids"] for p in ("p26-subject","p27-manual")})
                    for pk,d in source.items() if d["index"] in (101,105,109)}
        info(f"historical audit complete positives={len(cases)} versions={len(by_v)}")
    if checked!=set(decisions()) or before!=active():
        raise ValueError("审核覆盖或手册清单不一致")
    out["summary"] = dict(groups=len(out["groups"]),reviewed=len(checked),
        candidates=sum(len(r["scanned"]) for r in out["groups"]),
        accepted=sum(len(r["any_of"])-1 for r in out["groups"]))
    out["historical_gpu"] = audit_gpu(out["groups"])
    return out


def main():
    info("equivalence review started")
    out = audit_all()
    OUT.mkdir(exist_ok=True,parents=True)
    path = OUT/"review.json"
    path.write_text(json.dumps(out,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
    info(f"review counts={out['summary']} output={path}")


if __name__=="__main__":
    execute(main)
