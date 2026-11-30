"""
Hand-check the judges: sample 20% of their decisions, then measure agreement.

  sample  Writes data/eval/phase2/review/judge_review_sample.csv: a seeded 20%
          sample of top-1 root-cause verdicts and of remediation verdicts, with
          empty human_verdict / human_notes columns. Opens in Excel.
  blind   Writes data/eval/phase2/review/judge_review_blind.csv: a seeded subset
          of that sample (30 per kind by default) WITHOUT the judge's verdict,
          reasoning, model or config, so the reviewer is not anchored by them.
          Refuses to overwrite a sheet that already has answers.
  agree   Reports judge-human agreement per kind with a 95% interval, listing
          every disagreement. With --blind it reads the blind sheet and joins
          the judge's verdicts from the full sample by review_id.

For rca_top1 rows, human_verdict is the candidate id you think the hypothesis
matches, or "none". For remediation rows it is correct, partial or incorrect
(see docs/evaluation-judges.md for the rule).

Usage:
    uv run python scripts/eval_review_sheet.py sample
    uv run python scripts/eval_review_sheet.py blind
    uv run python scripts/eval_review_sheet.py agree [--blind]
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

BLIND_SHEET = PHASE2_DIR / "review" / "judge_review_blind.csv"
BLIND_FIELDS = ["review_id", "kind", "incident_id", "to_grade", "options", "human_verdict", "human_notes"]
BLIND_PER_KIND = 30
BLIND_SEED = 20261129
REMEDIATION_VERDICTS = {"correct", "partial", "incorrect"}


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


def _read(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def blind(sheet: Path = SHEET, out: Path = BLIND_SHEET, per_kind: int = BLIND_PER_KIND,
          seed: int = BLIND_SEED, force: bool = False) -> int:
    if out.exists() and not force and any(r["human_verdict"].strip() for r in _read(out)):
        print(f"ERROR: {out} already has answers; not overwriting them (pass --force to replace).")
        return 1
    rows = _read(sheet)
    rng = random.Random(seed)
    picked = []
    for kind in ("rca_top1", "remediation"):
        pool = [r for r in rows if r["kind"] == kind]
        picked += rng.sample(pool, min(per_kind, len(pool)))
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=BLIND_FIELDS)
        writer.writeheader()
        for r in picked:
            writer.writerow({"review_id": r["review_id"], "kind": r["kind"], "incident_id": r["incident_id"],
                             "to_grade": r["shown_to_judge"], "options": r["options"],
                             "human_verdict": "", "human_notes": ""})
    print(f"Wrote {len(picked)} rows without the judge's answers "
          f"({sum(r['kind'] == 'rca_top1' for r in picked)} root cause, "
          f"{sum(r['kind'] == 'remediation' for r in picked)} remediation) -> {out}")
    return 0


def _valid(row: dict) -> bool:
    answer = row["human_verdict"].strip().lower()
    if row["kind"] == "remediation":
        return answer in REMEDIATION_VERDICTS
    ids = {line.split(":", 1)[0].strip().lower() for line in row["options"].splitlines() if ":" in line}
    return answer == "none" or answer in ids


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion k/n."""
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def agree(path: Path = SHEET, blind_path: Path | None = None) -> int:
    rows = _read(path)
    if blind_path is not None:
        # The reviewer's answers come from the blind sheet; the judge's from the full sample.
        judge = {r["review_id"]: r for r in rows}
        rows = [{**judge[b["review_id"]], "human_verdict": b["human_verdict"], "human_notes": b["human_notes"]}
                for b in _read(blind_path)]
    filled = [r for r in rows if r["human_verdict"].strip()]
    print(f"{len(filled)} of {len(rows)} rows have a human verdict.")
    invalid = [r for r in filled if not _valid(r)]
    for r in invalid:
        print(f"  NOT COUNTED {r['review_id']}: {r['human_verdict']!r} is not a valid answer for {r['kind']}")
    for kind in ("rca_top1", "remediation"):
        subset = [r for r in filled if r["kind"] == kind and r not in invalid]
        if not subset:
            continue
        same = [r for r in subset if r["human_verdict"].strip().lower() == r["judge_verdict"].strip().lower()]
        lo, hi = _wilson(len(same), len(subset))
        print(f"  {kind}: judge agrees with you on {len(same)}/{len(subset)} = {len(same) / len(subset):.1%} "
              f"(95% CI {lo:.0%}-{hi:.0%})")
        for r in subset:
            if r not in same:
                print(f"    {r['review_id']} {r['incident_id']} {r['config']}: judge={r['judge_verdict']} you={r['human_verdict']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["sample", "blind", "agree"])
    parser.add_argument("--blind", action="store_true", help="agree: read the answers from the blind sheet")
    parser.add_argument("--force", action="store_true", help="blind: replace a sheet that already has answers")
    args = parser.parse_args()
    if args.command == "sample":
        return sample()
    if args.command == "blind":
        return blind(force=args.force)
    return agree(blind_path=BLIND_SHEET if args.blind else None)


if __name__ == "__main__":
    sys.exit(main())
