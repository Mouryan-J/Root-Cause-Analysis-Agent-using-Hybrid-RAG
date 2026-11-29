"""
Compare remediation quality between two diagnosis result files, paired by incident.

Written for the remediation change (docs/evaluation-remediation.md). The
"before" and "after" runs use the same incidents, retriever and RCA model, so
the per-incident difference isolates the remediation step. Over the usable
runs of one config and split, each file gets:
  - RCA guardrails: Top-1, Top-3 and evidence precision (as in eval_report.py);
  - remediation: correct, correct or partial, key actions covered (share of the
    answer key's key actions the plan contains) and runs recommending a wrong
    action.
Rates are per-incident means over runs, because runs of one incident are
correlated. Each difference (after - before) comes with a 95% bootstrap
interval and a two-sided sign-flip randomization test over incidents.

Incidents with "remediation_checks" (data/eval/remediation/cases.jsonl) get
deterministic text checks on every run's plan instead, with the plans printed.

Usage:
    uv run python scripts/eval_remediation_report.py --before A.jsonl --after B.jsonl --split dev
    uv run python scripts/eval_remediation_report.py --before A.jsonl --after B.jsonl \\
        --cases data/eval/remediation/cases.jsonl --json data/eval/remediation/results/summary.json
"""
from __future__ import annotations

import argparse
import functools
import json
import re
import sys
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from rootcause.evaluation.datasets import DIAGNOSIS_INCIDENTS_PATH, load_jsonl
from rootcause.evaluation.metrics import bootstrap_ci, mean, paired_sign_flip_p
from rootcause.evaluation.scoring import plan_checks
from rootcause.rag.loader import DATA_DIR

CASES_PATH = DATA_DIR / "eval" / "remediation" / "cases.jsonl"
HELDOUT_PATH = DATA_DIR / "eval" / "remediation" / "heldout_rollback.jsonl"
# A rollback-type step or answer-key action, and a dotted version number in a step.
ROLLBACK = re.compile(r"(?i)roll(ing)?[ -]?back|revert|downgrade")
VERSION = re.compile(r"\bv?(\d+\.\d+(?:\.\d+)?)\b")

# name -> per-run value (None: this run does not count for the metric)
RunMetric = Callable[[dict], float | None]


def _usable(r: dict) -> bool:
    return r["status"] == "ok" and not r.get("fallback")


def _judgement(r: dict) -> dict | None:
    j = r.get("remediation_judgement") or {}
    return j if j.get("verdict") else None


def _verdict_in(*verdicts: str) -> RunMetric:
    def metric(r: dict) -> float | None:
        j = _judgement(r)
        return None if j is None else float(j["verdict"] in verdicts)
    return metric


def _key_actions_covered(r: dict) -> float | None:
    j = _judgement(r)
    return None if j is None else mean([float(c) for c in j["key_actions_covered"]])


def _first_key_action(r: dict) -> float | None:
    """1 if the plan covers the answer key's first key action (in the rollback
    held-out set, for incidents where the deploy is the cause: the rollback)."""
    j = _judgement(r)
    return None if j is None else float(bool(j["key_actions_covered"]) and j["key_actions_covered"][0])


def _wrong_action(r: dict) -> float | None:
    j = _judgement(r)
    return None if j is None else float(any(j["wrong_actions_recommended"]))


@functools.cache
def _incidents() -> dict[str, dict]:
    paths = (DIAGNOSIS_INCIDENTS_PATH, CASES_PATH, HELDOUT_PATH)
    return {i["incident_id"]: i for path in paths if path.exists() for i in load_jsonl(path)}


def _wrong_rollback(r: dict) -> float | None:
    """1 if the judge found a recommended wrong action that is a rollback, revert or downgrade."""
    j = _judgement(r)
    if j is None:
        return None
    wrong = _incidents()[r["incident_id"]]["ground_truth"]["remediation_wrong_actions"]
    return float(any(flag and ROLLBACK.search(text) for flag, text in zip(j["wrong_actions_recommended"], wrong, strict=False)))


def _incident_text(inc: dict) -> str:
    parts = [inc.get("alert_title", ""), inc.get("description", ""), *inc.get("logs_excerpt", [])]
    parts += [e["event"] for e in inc.get("timeline", [])]
    parts += [f"{k}: {v}" for k, v in (inc.get("metrics_snapshot") or {}).items()]
    return "\n".join(parts)


def _rollback_to_unknown_version(r: dict) -> float | None:
    """1 if a rollback step names a version number that appears nowhere in the incident
    (a heuristic for invented versions; the dataset's text is the reference)."""
    if r["status"] != "ok":
        return None
    text = _incident_text(_incidents()[r["incident_id"]])
    steps = r.get("remediation_steps") or []
    return float(any(
        ROLLBACK.search(s) and any(v not in text for v in VERSION.findall(s)) for s in steps
    ))


METRICS: dict[str, RunMetric] = {
    "top1": lambda r: float(_usable(r) and r["top1_correct"]),
    "top3": lambda r: float(_usable(r) and r["top3_correct"]),
    "remediation_correct": _verdict_in("correct"),
    "remediation_correct_or_partial": _verdict_in("correct", "partial"),
    "key_actions_covered": _key_actions_covered,
    "first_key_action_covered": _first_key_action,
    "runs_with_wrong_action": _wrong_action,
    "runs_with_wrong_rollback": _wrong_rollback,
    "runs_rolling_back_to_unknown_version": _rollback_to_unknown_version,
}


def _rows(path: Path, config: str, split: str, kind: str | None = None) -> list[dict]:
    rows = [r for r in load_jsonl(path) if "_meta" not in r and r.get("config") == config]
    rows = [r for r in rows if split == "all" or r.get("split") == split]
    if kind:
        rows = [r for r in rows if _incidents()[r["incident_id"]].get("rollback_kind") == kind]
    return rows


def _meta(path: Path) -> list[dict]:
    return [r["_meta"] for r in load_jsonl(path) if "_meta" in r]


def _per_incident(rows: list[dict], metric: RunMetric) -> dict[str, float]:
    values: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        v = metric(r)  # errored runs: wrong for top1/top3, unjudged (None) for remediation
        if v is not None:
            values[r["incident_id"]].append(v)
    return {iid: mean(v) for iid, v in values.items() if v}


def _evidence_precision(rows: list[dict]) -> float | None:
    ok = [r for r in rows if r["status"] == "ok"]
    cited = sum(r["evidence"]["n_cited"] for r in ok)
    return round(sum(r["evidence"]["n_grounded"] for r in ok) / cited, 4) if cited else None


def compare(before: list[dict], after: list[dict]) -> dict:
    out: dict = {
        "n_runs": {"before": len(before), "after": len(after)},
        "error_runs": {"before": sum(r["status"] != "ok" for r in before), "after": sum(r["status"] != "ok" for r in after)},
        "evidence_precision": {"before": _evidence_precision(before), "after": _evidence_precision(after)},
        "metrics": {},
    }
    for name, metric in METRICS.items():
        b, a = _per_incident(before, metric), _per_incident(after, metric)
        paired = sorted(set(b) & set(a))
        diffs = [a[i] - b[i] for i in paired]
        ci = bootstrap_ci(diffs)
        p = paired_sign_flip_p(diffs)
        out["metrics"][name] = {
            "before": round(mean(list(b.values())), 4) if b else None,
            "after": round(mean(list(a.values())), 4) if a else None,
            "n_paired_incidents": len(paired),
            "diff": round(mean(diffs), 4) if diffs else None,
            "diff_ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
            "p_sign_flip": round(p, 4) if p is not None else None,
            "incidents_up": sum(d > 0 for d in diffs),
            "incidents_down": sum(d < 0 for d in diffs),
        }
    return out


def case_report(rows: list[dict], cases: dict[str, dict]) -> dict:
    """Per run of each regression case: its plan, summary and check results."""
    out: dict = {}
    for r in sorted(rows, key=lambda r: (r["incident_id"], r["run"])):
        case = cases.get(r["incident_id"])
        if case is None or r["status"] != "ok":
            continue
        steps = r.get("remediation_steps") or []
        checks = plan_checks(case["remediation_checks"], steps, r.get("summary") or "")
        out.setdefault(r["incident_id"], []).append({
            "run": r["run"],
            "checks_passed": sum(checks.values()),
            "checks_total": len(checks),
            "checks": checks,
            "verdict": (r.get("remediation_judgement") or {}).get("verdict"),
            "key_actions_covered": (r.get("remediation_judgement") or {}).get("key_actions_covered"),
            "wrong_actions_recommended": (r.get("remediation_judgement") or {}).get("wrong_actions_recommended"),
            "top1_correct": r.get("top1_correct"),
            "remediation_steps": steps,
            "summary": r.get("summary"),
        })
    return out


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def _diff(m: dict, as_pct: bool) -> str:
    if m["diff"] is None:
        return "n/a"
    scale, unit = (100, " pts") if as_pct else (1, "")
    lo, hi = m["diff_ci95"]
    fmt = (lambda x: f"{x * scale:+.1f}") if as_pct else (lambda x: f"{x:+.3f}")
    p = "p < 0.001" if m["p_sign_flip"] < 0.001 else f"p = {m['p_sign_flip']:.3f}"
    return f"{fmt(m['diff'])}{unit} [{fmt(lo)}, {fmt(hi)}], {p}, +{m['incidents_up']}/-{m['incidents_down']}"


def render(summary: dict) -> str:
    lines = [
        "| Metric | Before | After | Difference [95% CI], sign-flip p, incidents up/down |",
        "|---|---|---|---|",
    ]
    for name, m in summary["metrics"].items():
        as_pct = name != "key_actions_covered"
        show = _pct if as_pct else (lambda x: "n/a" if x is None else f"{x:.3f}")
        lines.append(f"| {name} | {show(m['before'])} | {show(m['after'])} | {_diff(m, as_pct)} |")
    ep = summary["evidence_precision"]
    lines.append(f"| evidence_precision | {_pct(ep['before'])} | {_pct(ep['after'])} | (micro-averaged, not paired) |")
    lines.append(f"\nRuns: before {summary['n_runs']['before']} ({summary['error_runs']['before']} errors), "
                 f"after {summary['n_runs']['after']} ({summary['error_runs']['after']} errors).")
    return "\n".join(lines)


def render_cases(label: str, report: dict) -> str:
    lines = []
    for iid, runs in report.items():
        lines.append(f"\n### {iid} ({label})")
        for run in runs:
            failed = [k for k, v in run["checks"].items() if not v]
            lines.append(f"\nRun {run['run']}: {run['checks_passed']}/{run['checks_total']} checks passed, "
                         f"judge {run['verdict']}, key actions {run['key_actions_covered']}, "
                         f"wrong actions {run['wrong_actions_recommended']}"
                         + (f"; failed: {', '.join(failed)}" if failed else ""))
            lines.extend(f"  {n}. {s}" for n, s in enumerate(run["remediation_steps"], 1))
            lines.append(f"  Summary: {run['summary']}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--config", default="full")
    parser.add_argument("--after-config", default=None,
                        help="config of the --after rows when it differs, e.g. full vs bare_llm (default: --config)")
    parser.add_argument("--split", choices=["all", "dev", "test", "case", "heldout"], default="dev")
    parser.add_argument("--kind", choices=["deploy_is_cause", "deploy_is_distractor"],
                        help="rollback held-out set only: incidents of this kind")
    parser.add_argument("--cases", type=Path, help="regression cases file: report their checks instead")
    parser.add_argument("--json", type=Path, help="also write the summary here")
    args = parser.parse_args()

    after_config = args.after_config or args.config
    before = _rows(args.before, args.config, "case" if args.cases else args.split, args.kind)
    after = _rows(args.after, after_config, "case" if args.cases else args.split, args.kind)
    if not before or not after:
        print(f"ERROR: no {args.config}/{after_config} rows for split {args.split!r} in one of the files")
        return 1

    summary: dict = {
        "before_file": args.before.as_posix(),
        "after_file": args.after.as_posix(),
        "config": args.config,
        "after_config": after_config,
        "split": "case" if args.cases else args.split,
        "kind": args.kind,
        "before_meta": _meta(args.before),
        "after_meta": _meta(args.after),
        "comparison": compare(before, after),
    }
    print(render(summary["comparison"]))
    if args.cases:
        cases = {c["incident_id"]: c for c in load_jsonl(args.cases) if c.get("remediation_checks")}
        summary["cases"] = {"before": case_report(before, cases), "after": case_report(after, cases)}
        print(render_cases("before", summary["cases"]["before"]))
        print(render_cases("after", summary["cases"]["after"]))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        print(f"\nWrote {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
