"""
Diagnosis benchmark (Phase 2): bare LLM vs retrieval only vs full pipeline.

Each incident runs through each configuration --runs times. Every run is
judged and appended to the raw results file as soon as it finishes:
  - root cause: the top 3 hypotheses are matched to the labeled candidate
    causes by scripts/judge.py (gpt-4o-mini, a different provider from the
    Claude RCA model);
  - remediation: graded against the incident's key/wrong actions by
    rootcause.evaluation.remediation_judge (Claude Haiku 5.5, a different
    provider from the gpt-4o-mini remediation agent);
  - evidence precision, per-step latency, token usage and estimated cost.

Re-running with the same --out skips runs already in the file, so an
interrupted run resumes and paid-for results are never lost.

Makes real, billed API calls (Anthropic, OpenAI, Cohere). Needs QDRANT_URL,
COHERE_API_KEY and a seeded Neo4j (NEO4J_URI/NEO4J_USER/NEO4J_PASSWORD).

Usage:
    uv run python scripts/eval_diagnosis.py --runs 3
    uv run python scripts/eval_diagnosis.py --model claude-haiku-5-5 --runs 3
    uv run python scripts/eval_diagnosis.py --limit 3 --runs 1 --out data/eval/phase2/results/pilot.jsonl
    uv run python scripts/eval_diagnosis.py --incidents-file data/eval/remediation/cases.jsonl --configs full
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from judge import judge_hypothesis
from langchain_core.callbacks import get_usage_metadata_callback

from rootcause.core.config import get_settings
from rootcause.db.neo4j_client import get_service_dependencies, init_neo4j
from rootcause.evaluation import cohere_limit
from rootcause.evaluation.datasets import DIAGNOSIS_INCIDENTS_PATH, RESULTS_DIR, load_jsonl
from rootcause.evaluation.experiments import EXPERIMENTS, apply_experiment, retriever_settings
from rootcause.evaluation.pipeline import CONFIGS, run_config
from rootcause.evaluation.pricing import (
    COHERE_EMBED_PER_QUERY,
    COHERE_RERANK_PER_SEARCH,
    usage_cost,
)
from rootcause.evaluation.remediation_judge import judge_remediation
from rootcause.evaluation.runinfo import REPO_ROOT, run_metadata
from rootcause.evaluation.scoring import api_failure, evidence_precision, judge_root_causes
from rootcause.rag.retriever import get_retriever

DEFAULT_OUT = RESULTS_DIR / "diagnosis_raw.jsonl"
_write_lock = threading.Lock()


def _key(model: str, config: str, incident_id: str, run: int) -> tuple:
    return (model, config, incident_id, run)


def _done_keys(path: Path) -> set[tuple]:
    if not path.exists():
        return set()
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if "_meta" not in row and row.get("status") == "ok":
                keys.add(_key(row["model"], row["config"], row["incident_id"], row["run"]))
    return keys


def _append(path: Path, row: dict) -> None:
    with _write_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _merge_usage(usage_by_step: dict[str, dict]) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for step_usage in usage_by_step.values():
        for model, u in step_usage.items():
            m = merged.setdefault(model, {"input_tokens": 0, "output_tokens": 0})
            m["input_tokens"] += u["input_tokens"]
            m["output_tokens"] += u["output_tokens"]
    return merged


def execute(incident: dict, config: str, run: int, model: str, vectors_on: bool) -> dict:
    base = {
        "model": model,
        "config": config,
        "incident_id": incident["incident_id"],
        "run": run,
        "split": incident["split"],
        "tier": incident["tier"],
        "category": incident["category"],
        "requires_graph": incident["requires_graph"],
    }
    try:
        result = run_config(incident, config)
    except Exception as exc:  # a crash outside the nodes' own fallbacks
        return {**base, "status": "error", "error": f"{type(exc).__name__}: {exc}"}

    state = result["state"]
    with get_usage_metadata_callback() as judge_cb:
        rca_scores = judge_root_causes(incident, state.get("root_causes") or [], judge_hypothesis)
        remediation = judge_remediation(incident, state.get("remediation_steps") or [])
    judge_usage = {m: {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)}
                   for m, u in judge_cb.usage_metadata.items()}

    # An API outage (connection drop, usage limit, rate limit) makes every node
    # fall back, which would otherwise be saved as an "ok" run that a resume
    # skips. Mark it as an error instead: it is rerun, and 5 in a row stop the run.
    outage = api_failure(result["step_errors"], (remediation or {}).get("error"))
    if outage:
        return {**base, "status": "error", "error": f"API failure: {outage}"}

    llm_usage = _merge_usage(result["usage"])
    llm_cost, unpriced = usage_cost(llm_usage)
    cohere_cost = 0.0
    if config != "bare_llm":
        cohere_cost = COHERE_RERANK_PER_SEARCH + (COHERE_EMBED_PER_QUERY if vectors_on else 0.0)
    judge_cost, judge_unpriced = usage_cost(judge_usage)

    retrieved = state.get("retrieved_docs") or []
    relevant = set(incident["relevant_runbooks"])
    return {
        **base,
        "status": "ok",
        "fallback": bool(state.get("fallback", False)),
        "step_errors": result["step_errors"],
        "model_used": state.get("model_used"),
        "timings_ms": result["timings_ms"],
        "usage_by_step": result["usage"],
        "system_cost_usd": round(llm_cost + cohere_cost, 6),
        "judge_cost_usd": round(judge_cost, 6),
        "unpriced_models": sorted(set(unpriced + judge_unpriced)),
        "triage": {
            "category": state.get("incident_category"),
            "search_query": state.get("search_query"),
            "key_signals": state.get("key_signals"),
        },
        "retrieved": [
            {"doc_id": d["doc_id"], "source": d.get("source"), "score": d.get("score"), "reranked": d.get("reranked")}
            for d in retrieved
        ],
        "relevant_runbook_retrieved": bool(relevant & {d["doc_id"] for d in retrieved}) if config != "bare_llm" else None,
        # A doc the reranker did not score means rerank failed or was skipped and the
        # fused order was used instead. (Phase 2 rows, written before docs carried
        # "reranked", inferred this from a score below the old 0.05 floor.)
        "rerank_suspect_failed": any(d.get("reranked") is False for d in retrieved),
        "service_graph": state.get("service_graph"),
        "root_causes": state.get("root_causes") or [],
        "root_causes_unfiltered": state.get("root_causes_unfiltered") or [],
        "contributing_factors": state.get("contributing_factors") or [],
        "remediation_steps": state.get("remediation_steps") or [],
        "summary": state.get("summary"),
        **rca_scores,
        "evidence": evidence_precision(state),
        "remediation_judgement": remediation,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default=None, help="RCA model (default: MODEL_RCA / settings)")
    parser.add_argument("--configs", default=",".join(CONFIGS))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--split", choices=["all", "dev", "test"], default="all")
    parser.add_argument("--limit", type=int, default=0, help="only the first N incidents (pilots)")
    parser.add_argument("--incidents", default="", help="comma-separated incident ids")
    parser.add_argument("--incidents-file", type=Path, default=DIAGNOSIS_INCIDENTS_PATH,
                        help="incidents to run (default: the Phase 2 diagnosis benchmark)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--allow-bm25-only", action="store_true", help="run even if vector search is down")
    parser.add_argument("--retrieval-experiment", choices=sorted(EXPERIMENTS),
                        help="run with a Phase 3 retrieval experiment's settings (default: production)")
    parser.add_argument("--cohere-rpm", type=int, default=cohere_limit.TRIAL_LIMIT_PER_MINUTE - 4,
                        help="Cohere calls per minute (default fits a Trial key)")
    parser.add_argument("--remediation-model", default=None,
                        help="remediation step's model (default: MODEL_REMEDIATION, else MODEL_AGENTS)")
    args = parser.parse_args()

    cohere_limit.install(calls_per_minute=args.cohere_rpm)  # never let a 429 degrade results
    if args.model:
        os.environ["MODEL_RCA"] = args.model
    if args.remediation_model:
        os.environ["MODEL_REMEDIATION"] = args.remediation_model
    get_settings.cache_clear()
    settings = get_settings()
    model = settings.model_rca
    configs = [c.strip() for c in args.configs.split(",") if c.strip()]
    missing = [k for k in ("anthropic_api_key", "openai_api_key", "cohere_api_key") if not getattr(settings, k)]
    if missing:
        print(f"ERROR: missing settings: {missing}")
        return 1

    # Graph: the full config is meaningless without it, so refuse to run silently empty.
    try:
        asyncio.run(init_neo4j())
    except Exception as exc:
        print(f"ERROR: Neo4j unavailable: {exc}")
        return 1
    probe = get_service_dependencies("payment-service")
    if not probe["depends_on"]:
        print("ERROR: Neo4j has no dependencies for payment-service. Seed it: python scripts/seed_graph.py")
        return 1

    retriever = get_retriever()
    apply_experiment(retriever, args.retrieval_experiment)
    retriever._init()  # after the settings: the BM25 index depends on the tokenizer
    vectors_on = retriever._use_vectors
    if not vectors_on and not args.allow_bm25_only:
        print("ERROR: vector search is off (QDRANT_URL / COHERE_API_KEY). Pass --allow-bm25-only to run anyway.")
        return 1

    incidents = load_jsonl(args.incidents_file)
    if args.split != "all":
        incidents = [i for i in incidents if i["split"] == args.split]
    if args.incidents:
        wanted = {s.strip() for s in args.incidents.split(",")}
        incidents = [i for i in incidents if i["incident_id"] in wanted]
    if args.limit:
        incidents = incidents[: args.limit]

    done = _done_keys(args.out)
    tasks = [
        (inc, config, run)
        for run in range(1, args.runs + 1)
        for inc in incidents
        for config in configs
        if _key(model, config, inc["incident_id"], run) not in done
    ]
    meta = run_metadata(
        kind="diagnosis", model=model, configs=configs, runs=args.runs, split=args.split,
        n_incidents=len(incidents), vectors_on=vectors_on, already_done=len(done), to_run=len(tasks),
        retrieval_experiment=args.retrieval_experiment, retriever_settings=retriever_settings(retriever),
        incidents_file=args.incidents_file.resolve().relative_to(REPO_ROOT).as_posix(),
        remediation_model=settings.model_remediation or settings.model_agents,
        # Proves which version of the incidents ran (line endings normalized).
        incidents_sha256=hashlib.sha256(args.incidents_file.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
    )
    _append(args.out, {"_meta": meta})
    print(f"Model {model} | {len(incidents)} incidents x {configs} x {args.runs} runs | "
          f"{len(done)} already done, {len(tasks)} to run | vectors {'on' if vectors_on else 'OFF'}")

    total_cost = 0.0
    errors_in_a_row = 0
    started = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(execute, inc, cfg, run, model, vectors_on): (inc, cfg, run) for inc, cfg, run in tasks}
        for n, future in enumerate(as_completed(futures), 1):
            row = future.result()
            _append(args.out, row)
            if row["status"] != "ok":
                errors_in_a_row += 1
                print(f"[{n}/{len(tasks)}] {row['incident_id']} {row['config']} run{row['run']}: ERROR {row['error']}")
                if errors_in_a_row >= 5:
                    print("Stopping: 5 errors in a row. Fix the cause and re-run to resume.")
                    pool.shutdown(cancel_futures=True)
                    return 1
                continue
            errors_in_a_row = 0
            total_cost += row["system_cost_usd"] + row["judge_cost_usd"]
            rem = (row["remediation_judgement"] or {}).get("verdict")
            print(
                f"[{n}/{len(tasks)}] {row['incident_id']} {row['config']:14s} run{row['run']} "
                f"top1={'Y' if row['top1_correct'] else 'n'} top3={'Y' if row['top3_correct'] else 'n'} "
                f"rem={rem} {row['timings_ms']['total'] / 1000:5.1f}s ${row['system_cost_usd']:.4f} "
                f"(spent so far ${total_cost:.2f})"
            )
    print(f"\nDone in {(time.time() - started) / 60:.1f} min. Estimated spend this run: ${total_cost:.2f}. "
          f"Results: {args.out}")
    if retriever.vector_failures or retriever.rerank_failures:
        print(f"WARNING: {retriever.vector_failures} vector and {retriever.rerank_failures} rerank failures "
              "during this run; affected runs used a degraded retriever.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
