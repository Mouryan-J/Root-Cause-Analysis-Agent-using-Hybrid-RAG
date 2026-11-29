"""
Retrieval benchmark: Recall@1, Recall@3, MRR, latency and cost.

Every configuration runs through the production HybridRetriever:
  bm25           BM25 only
  bm25_rerank    BM25 + Cohere rerank (what the old README table measured)
  hybrid         BM25 + Qdrant vectors fused with RRF
  hybrid_rerank  BM25 + vectors + Cohere rerank: production (retrieve 12, rerank to 6)

Rerank configurations return at most 6 documents, so their MRR is MRR@6;
the others return 10. A query counts as a hit if any expected doc appears.
Rerank runs record every reranked score, so the summary also shows recall at
other score floors (``rerank_floor_sweep``) without extra calls.

Phase 2 baseline (no --experiment) writes data/eval/phase2/results/retrieval_raw.jsonl
and retrieval_summary.json. A Phase 3 experiment (--experiment NAME) changes one
retriever setting and writes data/eval/phase3/results/retrieval_<NAME>_<split>.jsonl
and ..._summary.json; tune on --split dev, report test only at the end.

Needs QDRANT_URL and COHERE_API_KEY (Cohere calls are billed, about $0.45 per
rerank config per 220 queries).

Usage:
    uv run python scripts/eval_retrieval.py [--configs bm25,hybrid_rerank]
    uv run python scripts/eval_retrieval.py --experiment rerank_full_doc --split dev --configs hybrid_rerank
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
    PHASE3_RESULTS_DIR,
    RESULTS_DIR,
    RETRIEVAL_QUERIES_PATH,
    load_jsonl,
    write_jsonl,
)
from rootcause.evaluation.experiments import EXPERIMENTS, apply_experiment, retriever_settings
from rootcause.evaluation.metrics import apply_floor, mean, percentile, recall_at_k, reciprocal_rank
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

FLOOR_SWEEP = (0.0, 0.005, 0.01, 0.02, 0.05, 0.1)


def run_query(retriever, query: str, cfg: dict, cohere_key: str) -> dict:
    failures_before = retriever.vector_failures
    rerank_failures_before = retriever.rerank_failures
    start = time.perf_counter()
    unfiltered = None
    if cfg["rerank"]:
        # The production path (retrieval_node uses the same search()). Ask for every
        # reranked score, then apply the production floor here.
        results = retriever.search(query, cohere_api_key=cohere_key, top_k=TOP_K, min_score=0.0, cut=False)
        unfiltered = {"ranked": [r.doc_id for r in results], "scores": [round(float(r.score), 5) for r in results]}
        results = retriever.cut([r for r in results if r.score >= retriever.min_rerank_score])
    else:
        results = retriever.retrieve(query, top_k=NO_RERANK_DEPTH)
    latency_ms = round((time.perf_counter() - start) * 1000, 1)
    cost = (COHERE_EMBED_PER_QUERY if cfg["vectors"] else 0.0) + (COHERE_RERANK_PER_SEARCH if cfg["rerank"] else 0.0)
    row = {
        "ranked": [r.doc_id for r in results],
        "scores": [round(float(r.score), 5) for r in results],
        "latency_ms": latency_ms,
        "vector_failed": retriever.vector_failures > failures_before,
        "rerank_failed": retriever.rerank_failures > rerank_failures_before,
        "cost_usd": cost,
    }
    if unfiltered is not None:
        row["ranked_unfiltered"] = unfiltered["ranked"]
        row["scores_unfiltered"] = unfiltered["scores"]
    return row


def _floor_sweep(subset: list[dict]) -> dict | None:
    rows = [r for r in subset if "ranked_unfiltered" in r]
    if not rows:
        return None
    sweep = {}
    for floor in FLOOR_SWEEP:
        kept = [apply_floor(r["ranked_unfiltered"], r["scores_unfiltered"], floor) for r in rows]
        sweep[str(floor)] = {
            "recall@1": round(mean([recall_at_k(k, r["expected_docs"], 1) for k, r in zip(kept, rows, strict=True)]), 4),
            "recall@3": round(mean([recall_at_k(k, r["expected_docs"], 3) for k, r in zip(kept, rows, strict=True)]), 4),
            "empty_results": sum(1 for k in kept if not k),
        }
    return sweep


def summarize(rows: list[dict]) -> dict:
    def block(subset: list[dict]) -> dict:
        if not subset:
            return {"n": 0}
        out = {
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
        sweep = _floor_sweep(subset)
        if sweep:
            out["rerank_floor_sweep"] = sweep
        return out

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
    parser.add_argument("--experiment", choices=sorted(EXPERIMENTS),
                        help="Phase 3 experiment; results go to data/eval/phase3/results/")
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument("--cohere-rpm", type=int, default=cohere_limit.TRIAL_LIMIT_PER_MINUTE - 4,
                        help="Cohere calls per minute (default fits a Trial key; production keys allow far more)")
    args = parser.parse_args()
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    unknown = set(configs) - set(CONFIGS)
    if unknown:
        parser.error(f"unknown configs: {sorted(unknown)}")
    if args.experiment is None and args.split != "all":
        parser.error("--split needs --experiment; the Phase 2 baseline files always cover all queries")

    cohere_limit.install(calls_per_minute=args.cohere_rpm)  # never let a 429 degrade results
    settings = get_settings()
    queries = load_jsonl(RETRIEVAL_QUERIES_PATH)
    if args.split != "all":
        queries = [q for q in queries if q["split"] == args.split]
    retriever = get_retriever()
    settings_changed = apply_experiment(retriever, args.experiment)
    retriever._init()  # after the settings: the BM25 index depends on the tokenizer
    vectors_available = retriever._use_vectors
    if any(CONFIGS[c]["vectors"] for c in configs) and not vectors_available:
        print("ERROR: vector search is not available (check QDRANT_URL / COHERE_API_KEY and the logs above).")
        return 1
    if any(CONFIGS[c]["rerank"] for c in configs) and not settings.cohere_api_key:
        print("ERROR: COHERE_API_KEY is not set; rerank configurations cannot run.")
        return 1

    meta = run_metadata(
        kind="retrieval",
        experiment=args.experiment,
        retriever_settings={**retriever_settings(retriever), "n_units": len(retriever._units)},
        experiment_settings=settings_changed,
        split=args.split,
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

    if args.experiment is None:
        raw_path = RESULTS_DIR / "retrieval_raw.jsonl"
        summary_path = RESULTS_DIR / "retrieval_summary.json"
    else:
        stem = f"retrieval_{args.experiment}_{args.split}"
        raw_path = PHASE3_RESULTS_DIR / f"{stem}.jsonl"
        summary_path = PHASE3_RESULTS_DIR / f"{stem}_summary.json"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    write_jsonl(raw_path, [{"_meta": meta}] + rows)
    summary = {"_meta": meta, **summarize(rows)}
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nRaw results: {raw_path}\nSummary:     {summary_path}\n")

    print(f"{'config':15s} {'split':5s} {'n':>4s} {'R@1':>6s} {'R@3':>6s} {'MRR':>6s} {'empty':>5s} {'p50 ms':>7s} "
          f"{'vec fail':>8s} {'rr fail':>7s}")
    for config in configs:
        for split in ("dev", "test"):
            s = summary[config].get(split)
            if s:
                print(
                    f"{config:15s} {split:5s} {s['n']:4d} {s['recall@1']:6.3f} {s['recall@3']:6.3f} "
                    f"{s['mrr']:6.3f} {s['empty_results']:5d} {s['latency_ms_p50']:7.0f} {s['vector_failures']:8d} "
                    f"{s['rerank_failures']:7d}"
                )
                for floor, f in (s.get("rerank_floor_sweep") or {}).items():
                    print(f"{'':15s} {'':5s} floor {floor:>5s}: R@1 {f['recall@1']:.3f}  R@3 {f['recall@3']:.3f}  "
                          f"empty {f['empty_results']}")
    failed = sum(r["vector_failed"] or r["rerank_failed"] for r in rows)
    if failed:
        print(f"\nWARNING: {failed} queries hit a vector or rerank failure; their results are not valid for this config.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
