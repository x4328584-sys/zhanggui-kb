"""CLI for the read-only live chunk audit."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path

from tokenizers import Tokenizer

from kb.eval.manual_audit.catalog import ROOT, execute, fingerprint, info, scan
from kb.eval.manual_audit.features import QUERY, analyze

IDS = "item version document source_file idx section chunk"
TABLES = {
    "01_lengths": ("chars oversized bge_tokens pair_tokens bge_over pair_over html_tags", lambda r: True),
    "02_tables": ("markdown html_opens html_tags fragment rows first_cols last_cols no_th repair_part "
                  "repair_join possible_join prev_idx chars pair_tokens pair_over complete_tables "
                  "max_table_tokens table_over",
                  lambda r: r["markdown"] or r["html_tags"]),
    "03_headings": ("depth section_size ordinal missing_leaf", lambda r: True),
    "04_steps": ("prev_idx same_section step_type step_from step_to", lambda r: r["step_edge"]),
    "05_images": ("images image_only captioned weak_local isolated chars", lambda r: r["images"]),
}


def counts(rows):
    return dict(chunks=len(rows), files=len({(r["version"], r["source_file"]) for r in rows}),
                lt200=sum(r["chars"]<200 for r in rows), lt500=sum(r["chars"]<500 for r in rows),
                mid=sum(500<=r["chars"]<=1200 for r in rows), long=sum(r["chars"]>1200 for r in rows),
                max_chars=max(r["chars"] for r in rows), max_pair=max(r["pair_tokens"] for r in rows),
                md_chunks=sum(bool(r["markdown"]) for r in rows),
                long_table_chunks=sum(bool(r["markdown"] or r["html_tags"]) and r["chars"]>1200 for r in rows),
                over_html=sum(r["html_tags"] and r["pair_over"] for r in rows),
                over_short=sum(r["chars"]<=1200 and r["pair_over"] for r in rows),
                repaired=sum(bool(r["repair_part"]) for r in rows),
                no_path=sum(not r["depth"] for r in rows),
                sections=sum(r["ordinal"]==1 for r in rows),
                multi=sum(r["ordinal"]==1 and r["section_size"]>1 for r in rows),
                later=sum(r["ordinal"]>1 for r in rows),
                step_same=sum(r["step_edge"] and r["same_section"] for r in rows),
                image_chunks=sum(bool(r["images"]) for r in rows),
                **{k: sum(r[k] for r in rows) for k in (
                    "oversized", "bge_over", "pair_over", "markdown", "html_opens", "html_tags",
                    "fragment", "no_th", "repair_join", "possible_join", "missing_leaf",
                    "step_edge", "images", "image_only", "captioned", "weak_local", "isolated",
                    "complete_tables", "table_over")})


def write_csv(path, keys, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            cells = {k: row[k] for k in keys}
            for k, v in cells.items():
                if isinstance(v, str) and v.lstrip().startswith(("=", "-", "+", "@")):
                    cells[k] = "'" + v
            writer.writerow(cells)


def run(out):
    from app.lm.reranker_utils import load_reranker_config
    from kb.import_process.item_services import load_item_config
    rr = load_reranker_config()
    cfg = load_item_config()
    b, r = [Tokenizer.from_file(str(ROOT / p / "tokenizer.json")) for p in (cfg.bge_model_path, rr.model_path)]
    for tk in (b, r):
        tk.no_padding()
        tk.no_truncation()
    all_rows, manuals, signatures = [], [], {}
    for i, cs, digest in scan():
        rows = analyze(cs, b, r, cfg.bge_chunk_max_length, rr.max_length)
        all_rows.extend(rows)
        signatures[cs[0]["import_version"]] = digest
        manuals.append(dict(id=i, item=cs[0]["item_name"], version=cs[0]["import_version"], **counts(rows)))
        if i % 5 == 0:
            info(f"checked versions={i+1} chunks={len(all_rows)}")
    stats = dict(versions=len(manuals), totals=counts(all_rows), digest=fingerprint(signatures),
                 manifests=signatures, sample_query=QUERY, bge_max=cfg.bge_chunk_max_length,
                 pair_max=rr.max_length, depth=Counter(r["depth"] for r in all_rows),
                 no_heading_manuals=sum(m["no_path"]==m["chunks"] for m in manuals))
    out.mkdir(parents=True, exist_ok=True)
    for name, (cols, select) in TABLES.items():
        write_csv(out / (name+".csv"), (IDS+" "+cols).split(), (r for r in all_rows if select(r)))
    write_csv(out/"manuals.csv", list(manuals[0]), manuals)
    (out/"summary.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    info(f"verified versions={len(manuals)} chunks={len(all_rows)} output={out.name}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)


if __name__ == "__main__":
    execute(main)
