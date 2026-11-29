"""
Retrieval benchmark (Phase 2): Recall@1, Recall@3, MRR, latency and cost.

Every configuration runs through the production HybridRetriever:
  bm25           BM25 only
  bm25_rerank    BM25 + Cohere rerank (what the old README table measured)
  hybrid         BM25 + Qdrant vectors fused with RRF
  hybrid_rerank  BM25 + vectors + Cohere rerank: production (retrieve 12, rerank to 6)

Rerank configurations return at most 6 documents, so their MRR is MRR@6;
the others return 10. A query counts as a hit if any expected doc appears.

Needs QDRANT_URL and COHERE_API_KEY (Cohere calls are billed, about $0.90 for
a full run). Writes data/eval/phase2/results/retrieval_raw.jsonl and
retrieval_summary.json.

Usage:
    uv run python scripts/eval_retrieval.py [--configs bm25,hybrid_rerank]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict

from rootcause.agents.retrieval import TOP_K
from rootcause.core.config import get_settings
from rootcause.evaluation import cohere_limit
from rootcause.evaluation.datasets import (
    RESULTS_DIR,
    RETRIEVAL_QUERIES_PATH,
    load_jsonl,
    write_jsonl,
)
from rootcause.evaluation.metrics import mean, percentile, recall_at_k, reciprocal_rank
from rootcause.evaluation.pricing import COHERE_EMBED_PER_QUERY, COHERE_RERANK_PER_SEARCH
from rootcause.evaluation.runinfo import run_metadata
from rootcause.rag.retriever import get_retriever

CONFIGS = {
    "bm25": {"vectors": False, "rerank": False},
    "bm25_rerank": {"vectors": False, "rerank": True},
    "hybrid": {"vectors": True, "rerank": False},
    "hybrid_rerank": {"vectors": True, "rerank": True},
}
NO_RERANK_DEPTH = 10


def run_query(retriever, query: str, cfg: dict, cohere_key: str) -> dict:
    failures_before = retriever.vector_failures
    rerank_failures_before = retriever.rerank_failures
    start = time.perf_counter()
    if cfg["rerank"]:
        results = retriever.retrieve(query, top_k=TOP_K * 2)
        results = retriever.rerank(query=query, results=results, cohere_api_key=cohere_key, top_k=TOP_K)
    else:
        results = retriever.retrieve(query, top_k=NO_RERANK_DEPTH)
    latency_ms = round((time.perf_counter() - start) * 1000, 1)
    cost = (COHERE_EMBED_PER_QUERY if cfg["vectors"] else 0.0) + (COHERE_RERANK_PER_SEARCH if cfg["rerank"] else 0.0)
    return {
        "ranked": [r.doc_id for r in results],
        "scores": [round(float(r.score), 5) for r in results],
        "latency_ms": latency_ms,
        "vector_failed": retriever.vector_failures > failures_before,
        "rerank_failed": retriever.rerank_failures > rerank_failures_before,
        "cost_usd": cost,
    }


def summarize(rows: list[dict]) -> dict:
    def block(subset: list[dict]) -> dict:
        if not subset:
            return {"n": 0}
        return {
            "n": len(subset),
            "recall@1": round(mean([recall_at_k(r["ranked"], r["expected_docs"], 1) for r in subset]), 4),
            "recall@3": round(mean([recall_at_k(r["ranked"], r["expected_docs"], 3) for r in subset]), 4),
            "mrr": round(mean([reciprocal_rank(r["ranked"], r["expected_docs"]) for r in subset]), 4),
            "latency_ms_p50": percentile([r["latency_ms"] for r in subset], 50),
            "latency_ms_p90": percentile([r["latency_ms"] for r in subset], 90),
            "empty_results": sum(1 for r in subset if not r["ranked"]),
            "vector_failures": sum(r["vector_failed"] for r in subset),
            "rerank_failures": sum(r.get("rerank_failed", False) for r in subset),
            "cost_usd": round(sum(r["cost_usd"] for r in subset), 4),
        }

    summary: dict = {}
    grouped: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        grouped[r["config"]].append(r)
    for config, subset in grouped.items():
        summary[config] = {}
        for split in ("all", "dev", "test"):
            in_split = subset if split == "all" else [r for r in subset if r["split"] == split]
            if not in_split:
                continue
            summary[config][split] = block(in_split)
            summary[config][split]["by_difficulty"] = {
                d: block([r for r in in_split if r["difficulty"] == d]) for d in ("easy", "medium", "hard")
            }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--configs", default=",".join(CONFIGS))
    args = parser.parse_args()
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    unknown = set(configs) - set(CONFIGS)
    if unknown:
        parser.error(f"unknown configs: {sorted(unknown)}")

    cohere_limit.install()  # Trial keys allow 40 calls/min; never let a 429 degrade results
    settings = get_settings()
    queries = load_jsonl(RETRIEVAL_QUERIES_PATH)
    retriever = get_retriever()
    retriever._init()
    vectors_available = retriever._use_vectors
    if any(CONFIGS[c]["vectors"] for c in configs) and not vectors_available:
        print("ERROR: vector search is not available (check QDRANT_URL / COHERE_API_KEY and the logs above).")
        return 1
    if any(CONFIGS[c]["rerank"] for c in configs) and not settings.cohere_api_key:
        print("ERROR: COHERE_API_KEY is not set; rerank configurations cannot run.")
        return 1

    meta = run_metadata(
        kind="retrieval",
        n_queries=len(queries),
        corpus_size=len(retriever._docs),
        top_k=TOP_K,
        configs=configs,
    )
    rows: list[dict] = []
    for config in configs:
        cfg = CONFIGS[config]
        print(f"[{config}] {len(queries)} queries ...")
        retriever._use_vectors = cfg["vectors"] and vectors_available
        try:
            for q in queries:
                result = run_query(retriever, q["query"], cfg, settings.cohere_api_key)
                rows.append({
                    "config": config,
                    "id": q["id"],
                    "split": q["split"],
                    "difficulty": q["difficulty"],
                    "style": q["style"],
                    "expected_docs": q["expected_docs"],
                    **result,
                })
        finally:
            retriever._use_vectors = vectors_available

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    raw_path = RESULTS_DIR / "retrieval_raw.jsonl"
    write_jsonl(raw_path, [{"_meta": meta}] + rows)
    summary = {"_meta": meta, **summarize(rows)}
    summary_path = RESULTS_DIR / "retrieval_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nRaw results: {raw_path}\nSummary:     {summary_path}\n")

    print(f"{'config':15s} {'split':5s} {'n':>4s} {'R@1':>6s} {'R@3':>6s} {'MRR':>6s} {'p50 ms':>7s} {'vec fail':>8s} {'rr fail':>7s}")
    for config in configs:
        for split in ("dev", "test"):
            s = summary[config].get(split)
            if s:
                print(
                    f"{config:15s} {split:5s} {s['n']:4d} {s['recall@1']:6.3f} {s['recall@3']:6.3f} "
                    f"{s['mrr']:6.3f} {s['latency_ms_p50']:7.0f} {s['vector_failures']:8d} {s['rerank_failures']:7d}"
                )
    failed = sum(r["vector_failed"] or r["rerank_failed"] for r in rows)
    if failed:
        print(f"\nWARNING: {failed} queries hit a vector or rerank failure; their results are not valid for this config.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
