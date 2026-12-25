"""用真实手册构造属性错配、捏造数值和错引等对照。零 API、不落正文。"""
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from app.query_process import numeric_audit
from kb.eval.phase25.common import save
from .catalog import execute, info
from .phase29_pairs import load_pairs
from .phase29_run import OUT


def controls(c,source):
    docs = [dict(text=source[r["pk"]]["content"],source_type="milvus",item_name=c["item"]) for r in c["refs"]]
    yes = c["item"]+"，"+c["positive"]
    no = c["item"]+"，"+c["negative"]
    ref = "["+str(c["gold"])+"]。"
    value = c["value"]+" "+c["unit"]
    other = "9997 "+c["unit"]
    if any("9997" in d["text"] for d in docs):
        raise ValueError("control value already present")
    return docs, {
        "concise_correct": (yes,value+ref),
        "missing_only": (no,"手册未说明该数值。"),
        "unasked": (no,"手册未说明该数值，但另一项为"+value+ref),
        "attribute_swapped": (no,value+ref),
        "fabricated": (yes,other+ref),
        "uncited": (yes,value+"。"),
        "invalid_reference": (yes,value+"[99]。"),
    }


def run():
    info("numeric challenge started")
    _,pairs,sources,seal=load_pairs()
    rows=[]
    for c in pairs:
        docs,group=controls(c,sources[c["version"]])
        for kind,(q,a) in group.items():
            result=numeric_audit.audit_answer(q,a,docs,single_attribute=True)
            rows.append(dict(kind=kind,id=c["id"],status=result["status"],reasons=result["reasons"]))
    counts={kind:dict(Counter(row["status"] for row in rows if row["kind"]==kind)) for kind in group}
    version=sha256(Path(numeric_audit.__file__).read_bytes()).hexdigest()
    path=OUT/("controls_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    save(path,dict(synthetic_answers=True,audit_sha256=version,seal=seal,rows=rows,counts=counts))
    info(f"numeric challenge completed checks={len(rows)} file={path.name}")


if __name__=="__main__":
    execute(run)
