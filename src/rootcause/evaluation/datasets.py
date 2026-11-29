"""Phase 2 eval datasets: loading, validation and the dev/test split.

The test split is held out: tune on dev only, and report test numbers to
compare configurations. Splits are assigned once, deterministically, by
scripts/eval_build_datasets.py and stored in each record's "split" field.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from rootcause.rag.loader import DATA_DIR

PHASE2_DIR = DATA_DIR / "eval" / "phase2"
RETRIEVAL_QUERIES_PATH = PHASE2_DIR / "retrieval_queries.jsonl"
DIAGNOSIS_INCIDENTS_PATH = PHASE2_DIR / "diagnosis_incidents.jsonl"
RESULTS_DIR = PHASE2_DIR / "results"
# Phase 3 experiments reuse the Phase 2 datasets; their results live apart so
# the Phase 2 baseline files are never overwritten.
PHASE3_RESULTS_DIR = DATA_DIR / "eval" / "phase3" / "results"

SPLIT_SEED = "rootcause-phase2"
DIFFICULTIES = ("easy", "medium", "hard")
QUERY_STYLES = (
    "log_line", "symptom_paraphrase", "metric_alert", "user_report",
    "multi_symptom", "cause_question", "terse",
)
SEVERITIES = ("critical", "high", "medium", "low")
INCIDENT_KEYS = (
    "incident_id", "tier", "category", "service", "severity", "alert_title", "description",
    "timeline", "logs_excerpt", "metrics_snapshot", "service_topology", "requires_graph",
    "relevant_runbooks", "candidate_causes", "ground_truth",
)
GROUND_TRUTH_KEYS = ("root_cause_id", "correct_remediation", "remediation_key_actions", "remediation_wrong_actions")


def load_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _stable_hash(text: str) -> str:
    return hashlib.sha256(f"{SPLIT_SEED}:{text}".encode()).hexdigest()


# ── Validation ───────────────────────────────────────────────────────────────


def validate_retrieval_query(q: dict, doc_ids: set[str]) -> list[str]:
    errors = []
    qid = q.get("id", "?")
    if not str(q.get("query", "")).strip():
        errors.append(f"{qid}: empty query")
    expected = q.get("expected_docs") or []
    if not expected or not 1 <= len(expected) <= 2:
        errors.append(f"{qid}: expected_docs must list 1 or 2 docs")
    for doc in expected:
        if doc not in doc_ids:
            errors.append(f"{qid}: unknown expected doc {doc}")
    if q.get("difficulty") not in DIFFICULTIES:
        errors.append(f"{qid}: bad difficulty {q.get('difficulty')!r}")
    if q.get("style") not in QUERY_STYLES:
        errors.append(f"{qid}: bad style {q.get('style')!r}")
    return errors


def validate_incident(inc: dict, doc_ids: set[str], graph_edges: dict[str, set[str]]) -> list[str]:
    """Check one incident. ``graph_edges`` maps service -> {"dep (dep_type)", ...}."""
    iid = inc.get("incident_id", "?")
    errors = [f"{iid}: missing key {k}" for k in INCIDENT_KEYS if k not in inc]
    if errors:
        return errors
    if inc["severity"] not in SEVERITIES:
        errors.append(f"{iid}: bad severity {inc['severity']!r}")
    if inc["tier"] not in (1, 2, 3):
        errors.append(f"{iid}: bad tier {inc['tier']!r}")
    candidates = inc["candidate_causes"]
    correct = [c for c in candidates if c.get("is_correct")]
    if len(correct) != 1:
        errors.append(f"{iid}: needs exactly one correct candidate, has {len(correct)}")
    if not 3 <= len(candidates) <= 4:
        errors.append(f"{iid}: needs 3-4 candidates, has {len(candidates)}")
    ids = [c.get("id") for c in candidates]
    if len(set(ids)) != len(ids):
        errors.append(f"{iid}: duplicate candidate ids")
    gt = inc["ground_truth"]
    errors += [f"{iid}: ground_truth missing {k}" for k in GROUND_TRUTH_KEYS if k not in gt]
    if correct and gt.get("root_cause_id") != correct[0].get("id"):
        errors.append(f"{iid}: ground_truth.root_cause_id does not match the correct candidate")
    if not 2 <= len(gt.get("remediation_key_actions") or []) <= 4:
        errors.append(f"{iid}: needs 2-4 remediation_key_actions")
    if not 1 <= len(gt.get("remediation_wrong_actions") or []) <= 3:
        errors.append(f"{iid}: needs 1-3 remediation_wrong_actions")
    for doc in inc["relevant_runbooks"]:
        if doc not in doc_ids:
            errors.append(f"{iid}: unknown relevant runbook {doc}")
    if inc["requires_graph"]:
        service = inc["service"]
        if service not in graph_edges:
            errors.append(f"{iid}: requires_graph but {service} is not in the seeded graph")
        else:
            topology = {t.split("->", 1)[1].strip() for t in inc["service_topology"] if "->" in t}
            if topology != graph_edges[service]:
                errors.append(
                    f"{iid}: service_topology {sorted(topology)} != graph {sorted(graph_edges[service])}"
                )
    return errors


# ── Splits ───────────────────────────────────────────────────────────────────


def assign_retrieval_splits(queries: list[dict], test_every: tuple[int, ...] = (1, 3)) -> None:
    """Hold out about 40% of queries as "test", balanced per runbook and difficulty.

    Within each primary runbook, queries are ordered by difficulty then by a
    seeded hash, and positions 1 and 3 of every 5 go to test.
    """
    by_doc: dict[str, list[dict]] = defaultdict(list)
    for q in queries:
        by_doc[q["expected_docs"][0]].append(q)
    for group in by_doc.values():
        group.sort(key=lambda q: (DIFFICULTIES.index(q["difficulty"]), _stable_hash(q["id"])))
        for i, q in enumerate(group):
            q["split"] = "test" if i % 5 in test_every else "dev"


def _hardness(inc: dict) -> tuple:
    return (bool(inc.get("requires_graph")), inc.get("tier", 0))


def assign_incident_splits(incidents: list[dict]) -> None:
    """Hold out half the incidents, keeping the two splits equally hard.

    Each primary runbook has a pair of incidents; one goes to each split, so
    both splits cover every runbook. Within pairs whose two incidents differ in
    hardness (needs the graph, then tier), the harder one alternates between
    test and dev, in seeded-hash order, so graph incidents and tiers are spread
    evenly instead of left to a coin flip per pair.
    """
    by_doc: dict[str, list[dict]] = defaultdict(list)
    for inc in incidents:
        by_doc[inc["relevant_runbooks"][0]].append(inc)
    groups = sorted(by_doc.values(), key=lambda g: _stable_hash(min(i["incident_id"] for i in g)))
    harder_to_test = True
    for group in groups:
        group.sort(key=lambda inc: (_hardness(inc), _stable_hash(inc["incident_id"])), reverse=True)
        if len(group) == 2 and _hardness(group[0]) != _hardness(group[1]):
            first, second = ("test", "dev") if harder_to_test else ("dev", "test")
            group[0]["split"], group[1]["split"] = first, second
            harder_to_test = not harder_to_test
            continue
        group.sort(key=lambda inc: _stable_hash(inc["incident_id"]))
        for i, inc in enumerate(group):
            inc["split"] = "test" if i % 2 == 1 else "dev"


# ── Turning an incident into pipeline input ─────────────────────────────────


def incident_log_text(inc: dict) -> str:
    """Timeline events then log lines, as one log block (the old v2 eval's format)."""
    lines = [f"[{e['t']}] {e['event']}" for e in inc.get("timeline", [])]
    lines.extend(inc.get("logs_excerpt", []))
    return "\n".join(lines)


def correct_cause_id(inc: dict) -> str:
    return next(c["id"] for c in inc["candidate_causes"] if c["is_correct"])
