"""
Build the Phase 2 eval datasets from drafts: validate, then assign the held-out split.

Reads  data/eval/phase2/drafts/retrieval_queries.jsonl and incidents_*.jsonl
Writes data/eval/phase2/retrieval_queries.jsonl and diagnosis_incidents.jsonl

A record that already has a split in the final file keeps it, so adding data
later never moves a test item into dev. Exits non-zero on any validation error.

Usage:
    uv run python scripts/eval_build_datasets.py
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict

from seed_graph import DEPENDENCIES

from rootcause.evaluation.datasets import (
    DIAGNOSIS_INCIDENTS_PATH,
    PHASE2_DIR,
    RETRIEVAL_QUERIES_PATH,
    assign_incident_splits,
    assign_retrieval_splits,
    load_jsonl,
    validate_incident,
    validate_retrieval_query,
    write_jsonl,
)
from rootcause.rag.loader import load_corpus

DRAFTS = PHASE2_DIR / "drafts"


def _graph_edges() -> dict[str, set[str]]:
    edges: dict[str, set[str]] = defaultdict(set)
    for src, dst, dep_type in DEPENDENCIES:
        edges[src].add(f"{dst} ({dep_type})")
    return edges


def _normalized(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _keep_existing_splits(rows: list[dict], final_path, id_key: str) -> list[dict]:
    """Return the rows that still need a split, after copying known splits over."""
    known = {r[id_key]: r["split"] for r in load_jsonl(final_path)} if final_path.exists() else {}
    for row in rows:
        if row[id_key] in known:
            row["split"] = known[row[id_key]]
    return [r for r in rows if "split" not in r]


def build_queries(doc_ids: set[str]) -> list[str]:
    queries = load_jsonl(DRAFTS / "retrieval_queries.jsonl")
    errors = [e for q in queries for e in validate_retrieval_query(q, doc_ids)]
    ids = Counter(q["id"] for q in queries)
    errors += [f"duplicate query id {i}" for i, n in ids.items() if n > 1]
    texts = Counter(_normalized(q["query"]) for q in queries)
    errors += [f"duplicate query text: {t[:60]}" for t, n in texts.items() if n > 1]
    if errors:
        return errors

    new = _keep_existing_splits(queries, RETRIEVAL_QUERIES_PATH, "id")
    if new:
        assign_retrieval_splits(new)
    write_jsonl(RETRIEVAL_QUERIES_PATH, queries)

    print(f"Retrieval queries: {len(queries)} -> {RETRIEVAL_QUERIES_PATH}")
    for split in ("dev", "test"):
        rows = [q for q in queries if q["split"] == split]
        by_diff = Counter(q["difficulty"] for q in rows)
        print(f"  {split:4s} n={len(rows):3d}  " + "  ".join(f"{d}={by_diff[d]}" for d in ("easy", "medium", "hard")))
    per_doc = Counter(q["expected_docs"][0] for q in queries)
    print(f"  per runbook: min={min(per_doc.values())} max={max(per_doc.values())} runbooks={len(per_doc)}")
    print(f"  two expected docs: {sum(len(q['expected_docs']) == 2 for q in queries)}")
    return []


def build_incidents(doc_ids: set[str]) -> list[str]:
    incidents = []
    for path in sorted(DRAFTS.glob("incidents_*.jsonl")):
        incidents.extend(load_jsonl(path))
    edges = _graph_edges()
    errors = [e for inc in incidents for e in validate_incident(inc, doc_ids, edges)]
    ids = Counter(inc.get("incident_id") for inc in incidents)
    errors += [f"duplicate incident id {i}" for i, n in ids.items() if n > 1]
    if errors:
        return errors

    incidents.sort(key=lambda inc: inc["incident_id"])
    new = _keep_existing_splits(incidents, DIAGNOSIS_INCIDENTS_PATH, "incident_id")
    if new:
        assign_incident_splits(new)
    write_jsonl(DIAGNOSIS_INCIDENTS_PATH, incidents)

    print(f"Diagnosis incidents: {len(incidents)} -> {DIAGNOSIS_INCIDENTS_PATH}")
    for split in ("dev", "test"):
        rows = [i for i in incidents if i["split"] == split]
        tiers = Counter(i["tier"] for i in rows)
        graph = sum(i["requires_graph"] for i in rows)
        print(
            f"  {split:4s} n={len(rows):3d}  tier1={tiers[1]} tier2={tiers[2]} tier3={tiers[3]}  requires_graph={graph}"
        )
    return []


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", choices=["queries", "incidents"], default=None)
    args = parser.parse_args()

    doc_ids = {d.doc_id for d in load_corpus()}
    errors = []
    if args.only in (None, "queries"):
        errors += build_queries(doc_ids)
    if args.only in (None, "incidents"):
        errors += build_incidents(doc_ids)
    if errors:
        print(f"\n{len(errors)} validation error(s):")
        for e in errors:
            print(f"  - {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
