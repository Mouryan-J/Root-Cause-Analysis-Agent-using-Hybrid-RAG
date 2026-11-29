"""
Summarize Phase 2 raw results into data/eval/phase2/results/summary.json and REPORT.md.

Accuracy is strict: a run that errored or hit the RCA fallback counts as
wrong (its rate is reported too). Confidence intervals bootstrap over
incidents, using each incident's mean over its runs, because runs of the same
incident are not independent. Evidence precision is micro-averaged over all
cited evidence of the top hypothesis (before the grounding filter).

Usage:
    uv run python scripts/eval_report.py [--diagnosis data/eval/phase2/results/diagnosis_raw.jsonl ...]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from rootcause.evaluation.datasets import RESULTS_DIR, load_jsonl
from rootcause.evaluation.metrics import bootstrap_ci, mean, percentile

CONFIG_ORDER = ("bare_llm", "retrieval_only", "full")


def _per_incident_rate(runs: list[dict], ok) -> list[float]:
    by_incident: dict[str, list[float]] = defaultdict(list)
    for r in runs:
        by_incident[r["incident_id"]].append(1.0 if ok(r) else 0.0)
    return [mean(v) for v in by_incident.values()]


def _rate_block(runs: list[dict], ok) -> dict:
    per_incident = _per_incident_rate(runs, ok)
    ci = bootstrap_ci(per_incident)
    return {
        "value": round(mean(per_incident), 4) if per_incident else None,
        "ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
    }


def _usable(r: dict) -> bool:
    return r["status"] == "ok" and not r.get("fallback")


def summarize_diagnosis(rows: list[dict]) -> dict:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["model"], r["config"])].append(r)

    out: dict = {}
    for (model, config), runs in sorted(groups.items()):
        for split in ("all", "dev", "test"):
            subset = runs if split == "all" else [r for r in runs if r["split"] == split]
            if not subset:
                continue
            ok_runs = [r for r in subset if r["status"] == "ok"]
            cited = sum(r["evidence"]["n_cited"] for r in ok_runs)
            grounded = sum(r["evidence"]["n_grounded"] for r in ok_runs)
            verdicts = [(r.get("remediation_judgement") or {}).get("verdict") for r in ok_runs]
            judged = [v for v in verdicts if v]
            graph_runs = [r for r in subset if r["requires_graph"]]
            retrieval_runs = [r for r in ok_runs if r.get("relevant_runbook_retrieved") is not None]
            block = {
                "n_incidents": len({r["incident_id"] for r in subset}),
                "n_runs": len(subset),
                "error_runs": sum(r["status"] != "ok" for r in subset),
                "fallback_rate": round(sum(bool(r.get("fallback")) for r in ok_runs) / len(ok_runs), 4) if ok_runs else None,
                "top1": _rate_block(subset, lambda r: _usable(r) and r["top1_correct"]),
                "top3": _rate_block(subset, lambda r: _usable(r) and r["top3_correct"]),
                "top1_requires_graph": _rate_block(graph_runs, lambda r: _usable(r) and r["top1_correct"]) if graph_runs else None,
                "consistency": None,
                "evidence_precision": round(grounded / cited, 4) if cited else None,
                "evidence_cited": cited,
                "remediation_correct": round(judged.count("correct") / len(judged), 4) if judged else None,
                "remediation_correct_or_partial": round((judged.count("correct") + judged.count("partial")) / len(judged), 4) if judged else None,
                "remediation_judge_failures": len(verdicts) - len(judged),
                "relevant_runbook_retrieved": round(sum(r["relevant_runbook_retrieved"] for r in retrieval_runs) / len(retrieval_runs), 4) if retrieval_runs else None,
                "latency_s_p50": round(percentile([r["timings_ms"]["total"] for r in ok_runs], 50) / 1000, 2) if ok_runs else None,
                "latency_s_p90": round(percentile([r["timings_ms"]["total"] for r in ok_runs], 90) / 1000, 2) if ok_runs else None,
                "cost_usd_per_run": round(mean([r["system_cost_usd"] for r in ok_runs]), 5) if ok_runs else None,
                "cost_usd_total": round(sum(r["system_cost_usd"] for r in ok_runs), 4),
                "judge_cost_usd_total": round(sum(r["judge_cost_usd"] for r in ok_runs), 4),
                "unpriced_models": sorted({m for r in ok_runs for m in r.get("unpriced_models", [])}),
            }
            # Consistency: share of incidents whose runs all agree on top-1 correctness.
            by_incident: dict[str, set] = defaultdict(set)
            for r in subset:
                by_incident[r["incident_id"]].add(_usable(r) and r["top1_correct"])
            multi = [v for k, v in by_incident.items() if sum(1 for r in subset if r["incident_id"] == k) > 1]
            block["consistency"] = round(sum(len(v) == 1 for v in multi) / len(multi), 4) if multi else None
            block["top1_by_tier"] = {
                str(t): _rate_block([r for r in subset if r["tier"] == t], lambda r: _usable(r) and r["top1_correct"])
                for t in (1, 2, 3) if any(r["tier"] == t for r in subset)
            }
            out.setdefault(model, {}).setdefault(config, {})[split] = block
    return out


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def _rate(b) -> str:
    if not b or b.get("value") is None:
        return "n/a"
    lo, hi = b["ci95"]
    return f"{b['value'] * 100:.1f}% [{lo * 100:.0f}-{hi * 100:.0f}]"


def render_markdown(retrieval: dict | None, diagnosis: dict, metas: list[dict]) -> str:
    lines = ["# Phase 2 evaluation results", "", "Generated by `scripts/eval_report.py` from the raw files in this folder.", ""]
    if retrieval:
        lines += ["## Retrieval", "", "| Config | Split | n | Recall@1 | Recall@3 | MRR | p50 latency |", "|---|---|---|---|---|---|---|"]
        for config, splits in retrieval.items():
            if config.startswith("_"):
                continue
            for split in ("dev", "test"):
                s = splits.get(split)
                if s and s.get("n"):
                    lines.append(
                        f"| {config} | {split} | {s['n']} | {_pct(s['recall@1'])} | {_pct(s['recall@3'])} | "
                        f"{s['mrr']:.3f} | {s['latency_ms_p50']:.0f} ms |"
                    )
        lines.append("")
    for model, configs in diagnosis.items():
        for split in ("test", "dev", "all"):
            present = [c for c in CONFIG_ORDER if split in configs.get(c, {})]
            if not present:
                continue
            lines += [
                f"## Diagnosis: {model}, {split} split", "",
                "Top-1/Top-3 show the mean with a 95% bootstrap interval over incidents.", "",
                "| Config | Incidents x runs | Top-1 | Top-3 | Top-1 (needs graph) | Evidence precision | Remediation correct | Correct or partial | Relevant runbook retrieved | Consistency | p50 latency | Cost per run |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|",
            ]
            for c in present:
                b = configs[c][split]
                lines.append(
                    f"| {c} | {b['n_incidents']} x {b['n_runs'] // max(b['n_incidents'], 1)} | {_rate(b['top1'])} | {_rate(b['top3'])} | "
                    f"{_rate(b['top1_requires_graph'])} | {_pct(b['evidence_precision'])} | {_pct(b['remediation_correct'])} | "
                    f"{_pct(b['remediation_correct_or_partial'])} | {_pct(b['relevant_runbook_retrieved'])} | {_pct(b['consistency'])} | "
                    f"{b['latency_s_p50']} s | ${b['cost_usd_per_run']:.4f} |"
                )
            lines.append("")
    lines += ["## Runs", ""]
    for m in metas:
        lines.append(f"- {m.get('kind')} {m.get('model', '')}: {m.get('timestamp')} commit {m.get('git_commit', '')[:10]}"
                     f"{' (uncommitted changes)' if m.get('git_dirty') else ''}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--diagnosis", nargs="*", type=Path, default=sorted(RESULTS_DIR.glob("diagnosis_raw*.jsonl")))
    args = parser.parse_args()

    metas, rows = [], []
    for path in args.diagnosis:
        for row in load_jsonl(path):
            (metas.append(row["_meta"]) if "_meta" in row else rows.append(row))
    # A resumed run may hold an error row and a later ok row for the same key: keep the latest.
    latest: dict[tuple, dict] = {}
    for r in rows:
        latest[(r["model"], r["config"], r["incident_id"], r["run"])] = r
    diagnosis = summarize_diagnosis(list(latest.values()))

    retrieval_path = RESULTS_DIR / "retrieval_summary.json"
    retrieval = json.loads(retrieval_path.read_text(encoding="utf-8")) if retrieval_path.exists() else None
    if retrieval:
        metas.insert(0, retrieval["_meta"])

    (RESULTS_DIR / "summary.json").write_text(
        json.dumps({"retrieval": retrieval, "diagnosis": diagnosis}, indent=2), encoding="utf-8"
    )
    report = render_markdown(retrieval, diagnosis, [m for m in metas if m.get("to_run", 1) or m.get("kind") == "retrieval"])
    (RESULTS_DIR / "REPORT.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
