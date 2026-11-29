"""Score one diagnosis run: judged accuracy and evidence precision."""
from __future__ import annotations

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
