"""从第一阶段 dev 报告回读已发布切片。只保存来源和分数，不写手册正文。"""
import argparse
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import datetime
import io
import json
import logging
import os
from pathlib import Path
import sys
import time
import traceback
from uuid import uuid4

from app.query_process.tuning import use_query_profile
from kb.milvus_filters import build_milvus_string_in_filter
from .retrieval_data import DATA, ROOT, load_cases, require, snapshot, source_key, verify_active
from .retrieval_eval import fingerprint


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_reference(folder, cases):
    report = read_json(folder/"report.json")
    cfg = report["config"]
    frozen = read_json(DATA/"retrieval_baseline.json")
    require(cfg["profile"] == "p1-25x8" and cfg["split"] == "dev" and not cfg.get("case")
            and cfg["device"] == "cpu" and cfg["at"] == 5 and not cfg["hyde"]
            and not cfg["generation"] and report["vs_baseline"]["compatible"]
            and cfg["ann_candidate_k"] == [25, 25] and cfg["branch_top_k"] == 8
            and cfg["weights"] == [.8, .2] and cfg["plan"] == frozen["config"]["plan"]
            and report["dataset_sha256"] == frozen["dev_sha256"] == fingerprint(cases)
            and report["versions_sha256"] == frozen["versions_sha256"], "需要第一阶段 CPU 完整复测报告")
    rows = [json.loads(line) for line in (folder/"cases.jsonl").read_text(encoding="utf-8").splitlines()]
    require([r["id"] for r in rows] == [c["id"] for c in cases]
            and all(r["split"] == "dev" for r in rows), "题号或顺序不符")
    return report, rows


def read_documents(registry, client, rows):
    expected = {source_key(ref) for row in rows for ref in row["rrf"]["ranking"]}
    ids = sorted({key[1] for key in expected})
    docs = {}
    for start in range(0, len(ids), 32):
        clause = build_milvus_string_in_filter("source_chunk_id", ids[start:start+32])
        with registry.search_filter() as active:
            hits = client.query(registry.settings.milvus_chunk_collection,
                                filter=f"({active}) and ({clause})",
                                output_fields=["content", "file_title", "item_name", "source_chunk_id"],
                                limit=1024, consistency_level="Strong", timeout=registry.settings.timeout)
        require(len(hits) < 1024, "来源结果可能截断")
        for hit in hits:
            key = source_key(hit)
            if key in expected:
                require(key not in docs, "重复的生效来源")
                docs[key] = dict(item_name=key[0], source_chunk_id=key[1], source="local",
                                 title=hit["file_title"].strip(), text=hit["content"].strip())
    require(docs.keys() == expected, "候选切片缺失")
    return docs


def capture(folder, dest):
    import torch
    from app.lm.reranker_utils import load_reranker_config
    from app.query_process.agent.nodes.node_rerank import score_documents, select_evidence
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from kb.milvus_client import milvus_client
    from kb.milvus_versions import VersionRegistry

    cases = load_cases("dev")
    report, rows = read_reference(folder, cases)
    settings = load_search_settings()
    registry = VersionRegistry(settings)
    client = milvus_client.get_client(settings)
    versions, _ = verify_active(cases, registry, client)
    require(fingerprint(versions) == report["versions_sha256"], "发布版本不匹配")
    docs = read_documents(registry, client, rows)
    config = replace(load_reranker_config(), device="cpu", use_fp16=False)
    require((config.batch_size, config.max_length) ==
            (report["config"]["rerank_batch"], report["config"]["rerank_max_length"]), "模型参数变化")
    torch.set_num_threads(report["config"]["torch_threads"])
    dest.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    print("[INFO] CPU dev", len(rows), "sources", len(docs), "output", dest, flush=True)
    with (dest/"scores.jsonl").open("x", encoding="utf-8") as handle, use_query_profile("p1-25x8"):
        for i, (case, row) in enumerate(zip(cases, rows, strict=True), 1):
            items = [docs[source_key(ref)] for ref in row["rrf"]["ranking"]]
            with redirect_stderr(io.StringIO()):
                ranked = score_documents(case["question"], items, config)
                selected = select_evidence(ranked)
            require([source_key(r["doc"]) for r in selected] ==
                    [source_key(e) for e in row["rerank"]["ranking"]], "第一阶段筛选结果未复现")
            result = {"id": case["id"], "scores": [
                dict(item_name=r["doc"]["item_name"], source_chunk_id=r["doc"]["source_chunk_id"],
                     score=r["score"]) for r in ranked]}
            print(json.dumps(result, ensure_ascii=False), file=handle, flush=True)
            print(f"[OK] {i}/{len(rows)} {case['id']} elapsed={time.monotonic()-start:.1f}s", flush=True)
    require(versions == snapshot(registry), "评分过程中生效版本变化")
    info = {"reference": folder.name, "dataset_sha256": report["dataset_sha256"],
            "versions_sha256": report["versions_sha256"], "input_sha256": fingerprint(rows),
            "scores_sha256": fingerprint((dest/"scores.jsonl").read_text(encoding="utf-8")),
            "config": report["config"], "count": len(rows)}
    (dest/"manifest.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[OK] complete", dest, flush=True)


def main():
    parser = argparse.ArgumentParser(description="锁定第一阶段 dev 候选，复现 CPU 重排分数")
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT/"outputs"/"retrieval_eval")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    os.environ.update(HF_HUB_OFFLINE="1", RERANKER_DEVICE="cpu", TOKENIZERS_PARALLELISM="false")
    from kb.milvus_client import milvus_client
    try:
        capture(args.reference, args.output/(datetime.now().strftime("%Y%m%d_%H%M%S_scores_dev_")+uuid4().hex[:6]))
    finally:
        milvus_client.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[ERROR]", type(error).__name__,
              [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)],
              file=sys.stderr)
        raise SystemExit(1)
