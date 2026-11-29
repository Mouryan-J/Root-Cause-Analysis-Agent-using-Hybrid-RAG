"""
Remediation worker node.

Uses gpt-4o-mini (settings.model_agents) to write prioritised remediation steps
and a plain-English incident summary for this specific incident. Besides the
root causes it sees a size-bounded part of the incident (description, metrics,
and the evidence lines the RCA cited), so it can use the real names and check
current values, and it treats the retrieved runbooks as generic references to
adapt, not commands to copy.
Falls back to extracting steps directly from runbook excerpts when LLM unavailable.
"""
from __future__ import annotations

import json
import logging
import re

from pydantic import BaseModel

from rootcause.agents.state import IncidentState
from rootcause.core.config import get_settings
from rootcause.rag.excerpt import make_excerpt

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are the on-call engineer writing the fix plan for one production incident.

You are given the incident (its description, metrics and the evidence lines \
the root cause analysis cited), the root causes the analysis confirmed, less \
likely causes it could not rule out, contributing factors, and reference \
runbooks.

Produce the plan in three parts, each step a single actionable sentence. Use \
as few steps as the fix needs; do not pad a part to its maximum.
- stop_impact: 1-3 steps that stop or contain the damage now (for a change \
the primary cause blames, the rollback comes first).
- fix_cause: 1-3 steps that fix the confirmed root causes and repair their \
side effects.
- prevent_recurrence: 1-2 steps that stop this cause from coming back, for \
example an alert on the signal that showed it, a test or validation that \
would have caught the change, or a guard in the code or config. Always give \
at least one.
- summary: 2-3 plain-English sentences on what happened, why, and the first \
fix. Lead with the cause and its fix, not with a workaround.

Rules:
1. Fix the confirmed root causes, not the symptoms. Every confirmed root \
cause, and every side effect it caused (for example duplicate messages, \
emails or charges, lost or corrupted data, a backlog), needs at least one \
step that deals with it directly. Do not act on the less likely causes; at \
most, add one step that checks one of them.
2. Only the primary root cause (number 1, marked "primary") can call for a \
rollback. If it is a recent deploy, release, feature flag or config change, \
the first step is to roll it back or turn it off. Never roll back or revert \
a change that only another cause blames, even a confirmed one, and never \
just because it happened recently: deal with that cause in a later, targeted \
step instead. Name the version or value to return to only if the incident \
data gives it; never guess a version number (write "the previous release" \
instead).
3. Use this incident's real names and values (services, deployments, topics, \
queues, versions, hosts, config keys) from the incident data. The runbooks \
are generic: the names, numbers and commands in them are examples written \
for other systems. Adapt a runbook command to this incident or leave it out; \
never copy an example name or value. If a name you need is not in the \
incident data, write a placeholder such as <deployment-name>; never invent \
one.
4. Check the incident data before changing any setting or count. Never \
recommend setting something to the value it already has, or scaling to a \
size it already runs at. When you change a value, give the current and the \
new value.
5. Use a runbook step only if it addresses one of the root causes found here. \
Skip steps for causes the analysis did not find.
6. Do not add capacity (more replicas, partitions, shards or nodes, a bigger \
instance) or raise a limit (memory, heap, pool size, queue size, timeout, \
maxmemory, rate limit) unless a confirmed root cause says that this limit is \
too low for normal load. When usage grew because of a bug, a bad change or \
an abusive client, fix that instead: raising the limit only hides it.
7. Prefer concrete actions to generic advice such as "investigate" or \
"monitor"; a check that confirms the fix worked is fine."""

# Size bounds for the incident context in the prompt. The RCA step already saw
# the whole incident; remediation needs enough of it to use real names and to
# check current values, without a long description or a large metrics payload
# crowding out the root causes and runbooks.
MAX_DESCRIPTION_CHARS = 2000
MAX_METRICS_CHARS = 2000
MAX_METRIC_LINE_CHARS = 200
MAX_EVIDENCE_PER_CAUSE = 4
MAX_EVIDENCE_CHARS = 300
MAX_DOCS = 4
_CUT = " [...]"
# Root causes below this confidence are listed apart as "less likely" and the
# model is told not to act on them; the top-ranked root cause always counts as
# confirmed. On the dev split, acting on such alternatives (confidence
# 0.15-0.40) was the main source of wrong steps, mostly rolling back a recent
# deploy that the confirmed cause did not blame. On the test split, secondary
# causes at exactly 0.50 still led to wrong rollbacks
# (docs/evaluation-remediation.md), so only the primary (first) cause may call
# for a rollback; the prompt marks it.
CONFIRMED_CONFIDENCE = 0.5


class RemediationOutput(BaseModel):
    """The model's plan in three parts; the node joins them, in order, into the
    flat ``remediation_steps`` list the rest of the system uses.

    v3 had a single list capped at 8 and the model filled it in every run, so
    the last key actions, usually the prevention ones, were the ones missing
    (docs/evaluation-remediation.md). Separate parts make room for each.
    """

    stop_impact: list[str]
    fix_cause: list[str]
    prevent_recurrence: list[str]
    summary: str

    def steps(self) -> list[str]:
        parts = (self.stop_impact[:3], self.fix_cause[:3], self.prevent_recurrence[:2])
        return [s.strip() for part in parts for s in part if s and s.strip()]


def _clip(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` characters, with the cut marked."""
    if len(text) <= limit:
        return text
    return text[: limit - len(_CUT)].rstrip() + _CUT


def _format_metrics(metrics: dict | None) -> str:
    if not metrics:
        return "None provided."
    lines: list[str] = []
    used = 0
    for i, (key, value) in enumerate(metrics.items()):
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        line = _clip(f"- {key}: {shown}", MAX_METRIC_LINE_CHARS)
        if used + len(line) > MAX_METRICS_CHARS:
            lines.append(f"- [... {len(metrics) - i} more metrics omitted]")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _is_confirmed(index: int, rc: dict) -> bool:
    """The RCA lists root causes most likely first; the first always counts."""
    confidence = rc.get("confidence")
    return index == 0 or not isinstance(confidence, int | float) or confidence >= CONFIRMED_CONFIDENCE


def _format_less_likely(root_causes: list[dict]) -> str:
    lines = []
    for i, rc in enumerate(root_causes):
        if not _is_confirmed(i, rc):
            lines.append(f"- {str(rc.get('description', '')).strip()} (confidence: {rc['confidence']:.0%})")
    return "\n".join(lines) or "None."


def _format_root_causes(root_causes: list[dict]) -> str:
    confirmed = [rc for i, rc in enumerate(root_causes) if _is_confirmed(i, rc)]
    if not confirmed:
        return "Root cause undetermined."
    blocks = []
    for n, rc in enumerate(confirmed, 1):
        head = f"{n}. {'(primary) ' if n == 1 else ''}{str(rc.get('description', '')).strip()}"
        confidence = rc.get("confidence")
        if isinstance(confidence, int | float):
            head += f" (confidence: {confidence:.0%})"
        evidence = [" ".join(str(e).split()) for e in rc.get("evidence") or []]
        evidence = [e for e in evidence if e][:MAX_EVIDENCE_PER_CAUSE]
        lines = [head]
        if evidence:
            lines.append("   Evidence cited:")
            lines.extend(f"   - {_clip(e, MAX_EVIDENCE_CHARS)}" for e in evidence)
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


def _format_docs(docs: list[dict]) -> str:
    if not docs:
        return "No runbooks retrieved."
    return "\n\n".join(
        f"**{d['doc_id']}** — {d['title']}\n{make_excerpt(d['excerpt'])}" for d in docs[:MAX_DOCS]
    )


def build_prompt(state: IncidentState) -> str:
    """The user message for the remediation model, built from the pipeline state."""
    description = (state.get("description") or "").strip()
    root_causes = state.get("root_causes") or []
    factors = "\n".join(f"- {f}" for f in state.get("contributing_factors") or [])
    return (
        "## Incident\n"
        f"Service: {state.get('service')}, Severity: {state.get('severity')}\n"
        f"Title: {state.get('title')}\n"
        f"Description:\n{_clip(description, MAX_DESCRIPTION_CHARS) or 'None provided.'}\n\n"
        "## Metrics (current values: check them before changing any setting)\n"
        f"{_format_metrics(state.get('metrics'))}\n\n"
        "## Root Causes (confirmed by the analysis, with the evidence it cited)\n"
        f"{_format_root_causes(root_causes)}\n\n"
        "## Less Likely Causes (not confirmed: do not act on these)\n"
        f"{_format_less_likely(root_causes)}\n\n"
        f"## Contributing Factors\n{factors or 'None identified.'}\n\n"
        "## Reference Runbooks (generic: their names, values and commands are examples "
        "for other systems; adapt them to this incident)\n"
        f"{_format_docs(state.get('retrieved_docs') or [])}"
    )


def _extract_steps_from_runbooks(docs: list[dict]) -> list[str]:
    steps: list[str] = []
    for doc in docs[:3]:
        if doc.get("source") != "runbook":
            continue
        for line in doc.get("excerpt", "").splitlines():
            line = line.strip()
            m = re.match(r"^\d+\.\s+(.+)", line)
            if m:
                steps.append(m.group(1))
    return steps[:10] if steps else ["Refer to the retrieved runbooks for remediation guidance."]


def _fallback(state: IncidentState) -> dict:
    docs = state.get("retrieved_docs") or []
    root_causes = state.get("root_causes") or []
    summary = (
        f"Incident in {state.get('service', 'unknown service')} "
        f"({state.get('severity', '')} severity). "
        + (f"Likely cause: {root_causes[0]['description']}" if root_causes else "")
    )
    completed = list(state.get("completed_steps") or []) + ["remediation"]
    return {
        "remediation_steps": _extract_steps_from_runbooks(docs),
        "summary": summary,
        "completed_steps": completed,
    }


def remediation_node(state: IncidentState) -> dict:
    settings = get_settings()
    if not settings.openai_api_key:
        log.warning("openai_api_key not set, using fallback remediation")
        return _fallback(state)

    try:
        from langchain_openai import ChatOpenAI  # type: ignore[import]

        llm = ChatOpenAI(
            model=settings.model_agents,
            api_key=settings.openai_api_key,
            temperature=0,
        ).with_structured_output(RemediationOutput)

        result: RemediationOutput = llm.invoke([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_prompt(state)},
        ])

        steps = result.steps()
        if not steps:
            raise ValueError("remediation model returned no steps")
        completed = list(state.get("completed_steps") or []) + ["remediation"]
        log.info("Remediation complete: %d steps", len(steps))
        return {
            "remediation_steps": steps,
            "summary": result.summary,
            "completed_steps": completed,
        }

    except Exception as exc:
        log.warning("Remediation LLM failed, using fallback: %s", exc)
        result = _fallback(state)
        result["error"] = str(exc)
        return result
