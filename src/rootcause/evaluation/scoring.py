"""Score one diagnosis run: judged accuracy and evidence precision."""
from __future__ import annotations

import re
from collections.abc import Callable

from rootcause.agents.rca import _evidence_grounded, _grounding_sources
from rootcause.evaluation.datasets import correct_cause_id

# judge(hypothesis_text, candidate_causes) -> object with .matched_id and .reasoning
JudgeFn = Callable[[str, list[dict]], object]


def evidence_precision(state: dict) -> dict:
    """Share of the top hypothesis's cited evidence that matches real input.

    Measured on the model's output BEFORE the grounding filter (which would
    otherwise remove exactly the evidence this metric is meant to catch),
    against the same sources the filter uses: the incident fields, logs,
    metrics, the dependency graph the model was shown, and the retrieved docs.
    """
    raw = state.get("root_causes_unfiltered") or state.get("root_causes") or []
    if not raw:
        return {"n_cited": 0, "n_grounded": 0, "precision": None}
    cited = [e for e in raw[0].get("evidence") or [] if str(e).strip()]
    sources = _grounding_sources(state, state.get("retrieved_docs") or [])
    grounded = sum(1 for e in cited if _evidence_grounded(e, sources))
    return {
        "n_cited": len(cited),
        "n_grounded": grounded,
        "precision": round(grounded / len(cited), 3) if cited else None,
    }


def judge_root_causes(incident: dict, root_causes: list[dict], judge: JudgeFn) -> dict:
    """Judge the top 3 delivered hypotheses against the labeled candidate causes."""
    correct_id = correct_cause_id(incident)
    judged = []
    for rc in root_causes[:3]:
        verdict = judge(rc.get("description", ""), incident["candidate_causes"])
        judged.append({
            "description": rc.get("description", ""),
            "matched_id": verdict.matched_id,
            "reasoning": verdict.reasoning,
        })
    return {
        "judged_hypotheses": judged,
        "top1_correct": bool(judged) and judged[0]["matched_id"] == correct_id,
        "top3_correct": any(j["matched_id"] == correct_id for j in judged),
        "correct_cause_id": correct_id,
    }


def plan_checks(checks: dict, steps: list[str], summary: str = "") -> dict[str, bool]:
    """Deterministic text checks on one remediation plan; True means it passed.

    ``checks`` maps check names to regexes in four groups: "first_step" (must
    match the first step), "required" (must match some step), "forbidden" (must
    match no step) and "summary_forbidden" (must not match the summary). Used
    for regression cases whose failure is a specific string, such as a runbook
    example name copied into a command.
    """
    first = steps[0] if steps else ""
    results: dict[str, bool] = {}
    for name, pattern in (checks.get("first_step") or {}).items():
        results[f"first step {name}"] = bool(re.search(pattern, first))
    for name, pattern in (checks.get("required") or {}).items():
        results[f"has {name}"] = any(re.search(pattern, s) for s in steps)
    for name, pattern in (checks.get("forbidden") or {}).items():
        results[f"no {name}"] = not any(re.search(pattern, s) for s in steps)
    for name, pattern in (checks.get("summary_forbidden") or {}).items():
        results[f"summary: no {name}"] = not re.search(pattern, summary or "")
    return results


# Errors raised by the API clients (HTTP status errors, dropped connections,
# timeouts), as opposed to the model's own output failing to parse, which is
# real system behaviour and stays a scored result.
_API_FAILURE = re.compile(
    r"Error code: \d{3}|Connection error|APIConnectionError|APITimeoutError|Request timed out|"
    r"RateLimitError|usage limits|overloaded",
    re.IGNORECASE,
)


def api_failure(step_errors: dict[str, str] | None, judge_error: str | None = None) -> str | None:
    """Which step an API failure hit ("rca: Connection error."), or None.

    ``step_errors`` maps pipeline steps to the error each caught (the run's
    ``step_errors``); ``judge_error`` is the remediation judge's error, if any.
    """
    errors = dict(step_errors or {})
    if judge_error:
        errors["remediation_judge"] = judge_error
    for step, message in errors.items():
        if _API_FAILURE.search(str(message)):
            return f"{step}: {str(message)[:200]}"
    return None
