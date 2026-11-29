"""
Hand-check the judges: sample 20% of their decisions, then measure agreement.

  sample  Writes data/eval/phase2/review/judge_review_sample.csv: a seeded 20%
          sample of top-1 root-cause verdicts and of remediation verdicts, with
          empty human_verdict / human_notes columns. Opens in Excel.
  agree   Reads the filled-in CSV and reports judge-human agreement per kind,
          listing every disagreement.

For rca_top1 rows, human_verdict is the candidate id you think the hypothesis
matches, or "none". For remediation rows it is correct, partial or incorrect.

Usage:
    uv run python scripts/eval_review_sheet.py sample
    uv run python scripts/eval_review_sheet.py agree
"""
from __future__ import annotations

import argparse
import csv
import random
import sys
from pathlib import Path

from rootcause.evaluation.datasets import (
    DIAGNOSIS_INCIDENTS_PATH,
    PHASE2_DIR,
    RESULTS_DIR,
    load_jsonl,
)

SHEET = PHASE2_DIR / "review" / "judge_review_sample.csv"
FIELDS = [
    "review_id", "kind", "model", "config", "incident_id", "run", "shown_to_judge",
    "options", "judge_verdict", "judge_reasoning", "human_verdict", "human_notes",
]
SAMPLE_FRACTION = 0.2
SEED = 20261128


def _load_runs() -> list[dict]:
    latest: dict[tuple, dict] = {}
    for path in sorted(RESULTS_DIR.glob("diagnosis_raw*.jsonl")):
        for r in load_jsonl(path):
            if "_meta" not in r and r.get("status") == "ok":
                latest[(r["model"], r["config"], r["incident_id"], r["run"])] = r
    return list(latest.values())


def sample() -> int:
    incidents = {i["incident_id"]: i for i in load_jsonl(DIAGNOSIS_INCIDENTS_PATH)}
    runs = sorted(_load_runs(), key=lambda r: (r["model"], r["config"], r["incident_id"], r["run"]))
    rca, rem = [], []
    for r in runs:
        inc = incidents[r["incident_id"]]
        base = {"model": r["model"], "config": r["config"], "incident_id": r["incident_id"], "run": r["run"]}
        if r.get("judged_hypotheses"):
            top = r["judged_hypotheses"][0]
            rca.append({
                **base, "kind": "rca_top1",
                "shown_to_judge": top["description"],
                "options": "\n".join(f"{c['id']}: {c['label']}" for c in inc["candidate_causes"]),
                "judge_verdict": top["matched_id"], "judge_reasoning": top["reasoning"],
            })
        judgement = r.get("remediation_judgement") or {}
        if judgement.get("verdict"):
            gt = inc["ground_truth"]
            rem.append({
                **base, "kind": "remediation",
                "shown_to_judge": "\n".join(f"{i}. {s}" for i, s in enumerate(r["remediation_steps"], 1)),
                "options": "KEY: " + " | ".join(gt["remediation_key_actions"]) + "\nWRONG: " + " | ".join(gt["remediation_wrong_actions"]),
                "judge_verdict": judgement["verdict"], "judge_reasoning": judgement.get("reasoning", ""),
            })
    rng = random.Random(SEED)
    picked = []
    for pool in (rca, rem):
        k = max(1, round(len(pool) * SAMPLE_FRACTION)) if pool else 0
        picked += rng.sample(pool, k)
    SHEET.parent.mkdir(parents=True, exist_ok=True)
    with open(SHEET, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for n, row in enumerate(picked, 1):
            writer.writerow({"review_id": f"R{n:03d}", "human_verdict": "", "human_notes": "", **row})
    print(f"Wrote {len(picked)} decisions to review ({sum(p['kind'] == 'rca_top1' for p in picked)} root cause, "
          f"{sum(p['kind'] == 'remediation' for p in picked)} remediation) -> {SHEET}")
    return 0


def agree(path: Path = SHEET) -> int:
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    filled = [r for r in rows if r["human_verdict"].strip()]
    print(f"{len(filled)} of {len(rows)} rows have a human verdict.")
    for kind in ("rca_top1", "remediation"):
        subset = [r for r in filled if r["kind"] == kind]
        if not subset:
            continue
        same = [r for r in subset if r["human_verdict"].strip().lower() == r["judge_verdict"].strip().lower()]
        print(f"  {kind}: judge agrees with you on {len(same)}/{len(subset)} = {len(same) / len(subset):.1%}")
        for r in subset:
            if r not in same:
                print(f"    {r['review_id']} {r['incident_id']} {r['config']}: judge={r['judge_verdict']} you={r['human_verdict']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["sample", "agree"])
    args = parser.parse_args()
    return sample() if args.command == "sample" else agree()


if __name__ == "__main__":
    sys.exit(main())
