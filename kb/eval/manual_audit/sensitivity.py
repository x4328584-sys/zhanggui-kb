"""Token-only risk estimates, never used as content for answers."""
import argparse
import json
from pathlib import Path
import re

from kb.eval.manual_audit.catalog import ROOT, active, backup, execute, info, manifest
from kb.eval.manual_audit.features import QUERY, heading


def compact_table(t):
    # Length estimate only. Flattening does not preserve merged cells.
    t = re.sub(r"</tr\s*>", "\n", t, flags=re.I)
    t = re.sub(r"</t[dh]\s*>", " | ", t, flags=re.I)
    return re.sub(r"</?(?:table|thead|tbody|tfoot|tr|t[dh])\b[^>]*>", "", t, flags=re.I)


def evaluate(out):
    from app.lm.reranker_utils import load_reranker_config
    from kb.import_process.item_services import load_item_config
    from tokenizers import Tokenizer
    rr = load_reranker_config()
    cfg = load_item_config()
    stats = json.loads((out/"summary.json").read_text(encoding="utf8"))
    b, r = [Tokenizer.from_file(str(ROOT / p / "tokenizer.json")) for p in (cfg.bge_model_path, rr.model_path)]
    for tk in (b, r):
        tk.no_padding()
        tk.no_truncation()
    rows = active()
    if {v for v, _, _ in rows} != set(stats["manifests"]):
        raise RuntimeError("version drift")
    cases = []
    for pos, (version, name, path) in enumerate(rows):
        cs = backup(path)
        if manifest(cs) != stats["manifests"][version]:
            raise RuntimeError("backup drift")
        for c in cs:
            doc = c["content"].strip()
            title = c["file_title"].strip()+"\n"
            head = " > ".join(heading(c))
            prefix = head+"\n" if head else ""
            sizes = dict(bge_with_path=len(b.encode(name+"\n"+prefix+c["content"]).ids),
                         base=len(r.encode(QUERY,title+doc).ids),
                         rerank_with_path=len(r.encode(QUERY,title+prefix+doc).ids),
                         stripped=len(r.encode(QUERY,title+compact_table(doc)).ids))
            if sizes["bge_with_path"]>cfg.bge_chunk_max_length or max(sizes[k] for k in
                    ("base","rerank_with_path","stripped"))>rr.max_length:
                cases.append(dict(version=version, chunk=c["source_chunk_id"], idx=c["index"], **sizes))
        if pos%10 == 0:
            info(f"token sensitivity versions={pos+1}/{len(rows)}")
    result = dict(snapshot=stats["digest"], risks=cases,
                  bge_over_with_path=sum(c["bge_with_path"]>cfg.bge_chunk_max_length for c in cases),
                  base_over=sum(c["base"]>rr.max_length for c in cases),
                  rerank_over_with_path=sum(c["rerank_with_path"]>rr.max_length for c in cases),
                  stripped_over=sum(c["stripped"]>rr.max_length for c in cases))
    if result["base_over"] != stats["totals"]["pair_over"] or active()!=rows:
        raise RuntimeError("inconsistent sensitivity test")
    (out/"sensitivity.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    info(f"output={out.name} affected={len(cases)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    evaluate(parser.parse_args().output)


if __name__ == "__main__":
    execute(main)
