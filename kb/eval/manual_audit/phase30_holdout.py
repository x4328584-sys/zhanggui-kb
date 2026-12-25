"""P30 独立主体测试的来源隔离和预登记。不导入待测的主体解析函数。"""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from app.query_process.tuning import PROFILES
from .catalog import ROOT,active,backup,manifest,fingerprint,info
from .phase29_blind import AUDIT,SUITE,SEAL,_exclusions
from kb.eval.phase26.customer_cases import CASES,VALIDATION
from kb.eval.phase26.pair_cases import PAIRS
from kb.eval.phase25.common import DEV,PRIVATE

OUT=ROOT/"outputs/retrieval_eval/p30_independent_20261219"
QUESTIONS=Path(__file__).with_name("phase30_independent.json")
FROZEN="6a6c921b116f020143923d7acda8779b98dbb925e49533a545e59827b1742455"
ARMS=("p26-subject","p30-scope")
COUNTS={"primary":{"single":6,"pair":6,"guard":4},"extended":{"single":4,"pair":4,"guard":4},
        "control":{"buy":2,"series":2}}


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def norm(text):
    return re.sub(r"[\W_]+","",unicodedata.normalize("NFKC",text).casefold())


def stamp():
    from app.recommendation.cards import CATALOG
    frozen=OUT/"frozen_app.json"
    if digest(frozen)!=FROZEN or any(digest(ROOT/k)!=h for k,h in read(frozen).items()):
        raise ValueError("application drift")
    if replace(PROFILES[ARMS[0]],catalog_mentions=True)!=PROFILES[ARMS[1]]:
        raise ValueError("profile difference")
    files=[QUESTIONS,Path(__file__),ROOT/"docs/P30独立主体盲测登记.md",CATALOG,DEV,PRIVATE,
           *(SUITE.with_name(s+".py") for s in ("phase30_independent","phase30_judge","gpu_preview",
                         "phase29_blind","phase28_blind","catalog")),
           ROOT/"kb/eval/phase26/customer_cases.py",ROOT/"kb/eval/phase26/pair_cases.py",
           ROOT/"tests/check_catalog.py",ROOT/"tests/check_catalog_live.py",
           OUT.parent/"phase26_fresh_v3/.sealed/cases.json"]
    return fingerprint(dict(app=FROZEN,files={p.relative_to(ROOT).as_posix():digest(p) for p in files}))


def history(ds,names):
    old,used_hashes=_exclusions(ds,names)
    old.update(names[n] for c in ds["cases"] for n in c["items"])
    legacy=read(OUT.parent/"phase26_fresh_v3/.sealed/cases.json")+read(DEV)+read(PRIVATE)
    prior=(*CASES,*VALIDATION,*PAIRS)
    other={n for c in legacy for n in c["item_names"]}|{d["item_name"] for c in legacy for d in c["evidence"]}
    other.update(n for c in prior for n in c.targets)
    old.update(names[n] for n in other if n in names)
    questions={norm(c["query"]) for c in ds["cases"]}
    questions.update(norm(c["question"]) for c in legacy)
    questions.update(norm(c.question) for c in prior)
    for p in ds["excluded"]:
        data=read(SUITE.parent/p)
        rows=data if isinstance(data,list) else data.get("cases",data.get("pairs",[]))
        for r in rows:
            questions.update(norm(r[k]) for k in ("question","query","positive","negative") if k in r)
    return old,used_hashes,questions


def validate(cases,names,unseen,secondary,history_queries):
    if len(cases)!=32 or len(set(norm(c["query"]) for c in cases))!=32:
        raise ValueError("duplicate questions")
    for g,counts in COUNTS.items():
        if Counter(c["kind"] for c in cases if c["group"]==g)!=counts:
            raise ValueError("wrong cohort")
    for c in cases:
        items=set(c["items"])
        if (len(c["items"])!=len(items) or not items<=names.keys()
                or len(items)!={"single":1,"pair":2,"guard":0,"series":1,"buy":0}[c["kind"]]
                or norm(c["query"]) in history_queries or not norm(c["query"])):
            raise ValueError("invalid case")
        if c["group"]=="primary" and not items<=unseen:
            raise ValueError("not independent")
        if c["group"]=="extended" and not items<=secondary:
            raise ValueError("extension leak")
        if c["kind"]=="series":
            if len(set(c["variants"]))!=2 or any(s not in c["query"] or s not in c["items"][0] for s in c["variants"]):
                raise ValueError("missing series")
        if c["kind"]=="buy" and not c.get("category"):
            raise ValueError("no category")
    for group,expected in (("primary",unseen),("extended",secondary)):
        if {n for c in cases if c["group"]==group for n in c["items"]}!=expected:
            raise ValueError("uncovered product")


def verify():
    info("checking frozen source, versions and older suites")
    ds=read(SUITE)
    stamps=read(AUDIT/"summary.json")["manifests"]
    before=active()
    names={n:v for v,n,_ in before}
    if (len(names)!=len(before) or len(before)!=81 or set(stamps)!=set(names.values())
            or fingerprint(ds)!=SEAL or fingerprint(stamps)!=ds["snapshot"]):
        raise ValueError("versions changed")
    excluded,hashes,previous=history(ds,names)
    remaining={}
    for i,(v,name,path) in enumerate(before,1):
        docs=backup(path)
        if manifest(docs)!=stamps[v]:
            raise ValueError("original file drift")
        sources={d["source_file_sha256"] for d in docs}
        if v in excluded:
            hashes.update(sources)
        elif len(sources)==1 and re.fullmatch("[0-9a-f]{64}",next(iter(sources)) or ""):
            remaining[name]=next(iter(sources))
        if i%25==0:
            info(f"manifest checks {i}/81")
    available={n for n,h in remaining.items() if h not in hashes}
    tests=" ".join((ROOT/"tests"/p).read_text(encoding="utf8") for p in ("check_catalog.py","check_catalog_live.py"))
    secondary={n for n in available if n in tests}
    unseen=available-secondary
    sizes=[len(s) for s in (unseen,{remaining[n] for n in unseen},secondary,{remaining[n] for n in secondary})]
    if sizes!=[3,2,3,2] or len({remaining[n] for n in available})!=4:
        raise ValueError("unseen source count mismatch")
    cases=read(QUESTIONS)["cases"]
    validate(cases,names,unseen,secondary,previous)
    report=dict(stamp=stamp(),question_file=digest(QUESTIONS),app=FROZEN,snapshot=ds["snapshot"],
                old_versions=len(excluded),previous_questions=len(previous),active=len(before),
                primary_files=2,extended_files=2,counts=COUNTS)
    return report,before,cases
