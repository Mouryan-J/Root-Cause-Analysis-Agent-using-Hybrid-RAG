"""The blind judge-review sheet: it must hide the judge's answers, protect a
reviewer's answers, and join them back to the judge's verdicts for agreement."""
from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


@pytest.fixture()
def review():
    spec = importlib.util.spec_from_file_location("eval_review_sheet", ROOT / "scripts" / "eval_review_sheet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _read(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture()
def sample(review, tmp_path):
    rows = []
    for n in range(1, 5):
        rows.append({"review_id": f"R{n:03d}", "kind": "rca_top1", "model": "m", "config": "full",
                     "incident_id": f"INC-{n}", "run": "1", "shown_to_judge": f"hypothesis {n}",
                     "options": "cause_a: first cause\ncause_b: second: with a colon",
                     "judge_verdict": "cause_a", "judge_reasoning": f"SECRET-RCA-REASON-{n}",
                     "human_verdict": "", "human_notes": ""})
    for n in range(5, 9):
        rows.append({"review_id": f"R{n:03d}", "kind": "remediation", "model": "m", "config": "full",
                     "incident_id": f"INC-{n}", "run": "1", "shown_to_judge": f"1. step {n}",
                     "options": "KEY: a | b\nWRONG: c", "judge_verdict": "partial",
                     "judge_reasoning": f"SECRET-REM-REASON-{n}", "human_verdict": "", "human_notes": ""})
    path = tmp_path / "sample.csv"
    _write(path, review.FIELDS, rows)
    return path


def test_blind_sheet_hides_the_judges_answers(review, sample, tmp_path):
    out = tmp_path / "blind.csv"
    assert review.blind(sheet=sample, out=out, per_kind=2, seed=1) == 0
    rows = _read(out)
    assert list(rows[0]) == review.BLIND_FIELDS
    assert [r["kind"] for r in rows].count("rca_top1") == 2
    assert [r["kind"] for r in rows].count("remediation") == 2
    text = out.read_text(encoding="utf-8-sig")
    assert "SECRET" not in text and "judge" not in text.lower()
    assert all(r["human_verdict"] == "" for r in rows)


def test_blind_refuses_to_overwrite_answers(review, sample, tmp_path):
    out = tmp_path / "blind.csv"
    review.blind(sheet=sample, out=out, per_kind=2, seed=1)
    rows = _read(out)
    rows[0]["human_verdict"] = "cause_a"
    _write(out, review.BLIND_FIELDS, rows)
    before = out.read_text(encoding="utf-8-sig")
    assert review.blind(sheet=sample, out=out, per_kind=2, seed=2) == 1
    assert out.read_text(encoding="utf-8-sig") == before


def test_agree_joins_blind_answers_to_the_judge(review, sample, tmp_path, capsys):
    out = tmp_path / "blind.csv"
    review.blind(sheet=sample, out=out, per_kind=2, seed=1)
    rows = _read(out)
    rca = [r for r in rows if r["kind"] == "rca_top1"]
    rem = [r for r in rows if r["kind"] == "remediation"]
    rca[0]["human_verdict"], rca[1]["human_verdict"] = "cause_a", "none"      # 1 agree, 1 disagree
    rem[0]["human_verdict"], rem[1]["human_verdict"] = "Partial", "maybe"     # 1 agree, 1 invalid
    _write(out, review.BLIND_FIELDS, rows)
    assert review.agree(path=sample, blind_path=out) == 0
    printed = capsys.readouterr().out
    assert "4 of 4 rows have a human verdict" in printed
    assert "rca_top1: judge agrees with you on 1/2 = 50.0%" in printed
    assert "remediation: judge agrees with you on 1/1 = 100.0%" in printed
    assert "NOT COUNTED" in printed and "'maybe'" in printed


def test_wilson_interval(review):
    lo, hi = review._wilson(27, 30)
    assert 0.73 < lo < 0.75 and 0.96 < hi < 0.97
