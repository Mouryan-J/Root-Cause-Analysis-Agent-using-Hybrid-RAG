"""Judge whether a remediation plan fixes the incident's TRUE root cause.

The remediation steps under test are written by gpt-4o-mini, so this judge
runs on a different provider (Claude Haiku 5.5) to avoid a model grading its
own output. The verdict is computed in code from the per-action booleans, so
the rule is the same for every judgement. The prompt is published verbatim in
docs/evaluation-judges.md; keep the two in sync.
"""
from __future__ import annotations

import logging

from pydantic import BaseModel

from rootcause.core.config import get_settings

log = logging.getLogger(__name__)

REMEDIATION_JUDGE_MODEL = "claude-haiku-5-5"

REMEDIATION_JUDGE_PROMPT = """\
You are grading an incident remediation plan against the incident's TRUE root
cause. You are not grading writing quality.

You will be given:
1. The true root cause and a reference remediation written by the incident author.
2. KEY ACTIONS: each one is required for a correct remediation.
3. WRONG ACTIONS: steps that would be wrong here. They usually act on a
   tempting but incorrect explanation of the incident.
4. The remediation plan produced by the system under test.

For each key action, decide whether the plan contains it or a step with the
same effect. Different wording is fine. A vaguer step does not count: for
example "investigate the database" does not cover "terminate the idle
transactions holding connections".

For each wrong action, decide whether the plan recommends doing it. Mentioning
it only to rule it out, or as an optional later check, does not count.

Return one boolean per key action and one per wrong action, in the order
given, and a short reasoning that quotes the plan step behind each decision."""


class RemediationJudgement(BaseModel):
    key_actions_covered: list[bool]
    wrong_actions_recommended: list[bool]
    reasoning: str


def remediation_verdict(covered: list[bool], wrong: list[bool]) -> str:
    """correct: every key action covered and no wrong action recommended;
    incorrect: no key action covered; partial: anything in between."""
    if covered and all(covered) and not any(wrong):
        return "correct"
    if not any(covered):
        return "incorrect"
    return "partial"


def _fit(values: list[bool], n: int) -> tuple[list[bool], bool]:
    """Pad/trim the judge's list to n items; report whether it had to."""
    if len(values) == n:
        return values, False
    return (list(values) + [False] * n)[:n], True


def format_judge_input(incident: dict, remediation_steps: list[str]) -> str:
    gt = incident["ground_truth"]
    correct = next(c for c in incident["candidate_causes"] if c["is_correct"])
    key = "\n".join(f"{i}. {a}" for i, a in enumerate(gt["remediation_key_actions"], 1))
    wrong = "\n".join(f"{i}. {a}" for i, a in enumerate(gt["remediation_wrong_actions"], 1))
    plan = "\n".join(f"{i}. {s}" for i, s in enumerate(remediation_steps, 1)) or "(no steps)"
    return (
        f"## True root cause\n{correct['label']}\n\n"
        f"## Reference remediation\n{gt['correct_remediation']}\n\n"
        f"## KEY ACTIONS\n{key}\n\n"
        f"## WRONG ACTIONS\n{wrong}\n\n"
        f"## Plan under test\n{plan}"
    )


def judge_remediation(incident: dict, remediation_steps: list[str]) -> dict:
    """Grade one plan. Returns a dict with the verdict and the judge's raw output."""
    gt = incident["ground_truth"]
    n_key = len(gt["remediation_key_actions"])
    n_wrong = len(gt["remediation_wrong_actions"])
    settings = get_settings()
    if not settings.anthropic_api_key:
        return {"verdict": None, "error": "anthropic_api_key not set"}

    from langchain_anthropic import ChatAnthropic

    llm = ChatAnthropic(
        model=REMEDIATION_JUDGE_MODEL,
        api_key=settings.anthropic_api_key,
        max_tokens=2048,
    ).with_structured_output(RemediationJudgement)
    try:
        result: RemediationJudgement = llm.invoke([
            {"role": "user", "content": f"{REMEDIATION_JUDGE_PROMPT}\n\n{format_judge_input(incident, remediation_steps)}"},
        ])
    except Exception as exc:
        log.warning("Remediation judge failed for %s: %s", incident["incident_id"], exc)
        return {"verdict": None, "error": str(exc)}

    covered, covered_fixed = _fit(result.key_actions_covered, n_key)
    wrong, wrong_fixed = _fit(result.wrong_actions_recommended, n_wrong)
    return {
        "verdict": remediation_verdict(covered, wrong),
        "key_actions_covered": covered,
        "wrong_actions_recommended": wrong,
        "reasoning": result.reasoning,
        "judge_list_length_mismatch": covered_fixed or wrong_fixed,
        "judge_model": REMEDIATION_JUDGE_MODEL,
    }
