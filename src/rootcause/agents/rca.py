"""
RCA worker node.

Uses Claude Haiku (settings.model_rca, default claude-haiku-5-5) to synthesize 1-3 root causes from the
incident details and retrieved runbooks/postmortems.
Falls back to a heuristic summary when the API key is absent.
"""
from __future__ import annotations

import difflib
import json
import logging

from pydantic import BaseModel, Field, model_validator

from rootcause.agents.logs import log_excerpt
from rootcause.agents.state import IncidentState
from rootcause.core.config import get_settings
from rootcause.rag.excerpt import make_excerpt

log = logging.getLogger(__name__)

# Below this fuzzy-match ratio, a cited evidence string is considered
# unconnected to the actual logs/docs and dropped as likely fabricated.
GROUNDING_MATCH_THRESHOLD = 0.4

SYSTEM_PROMPT = """\
You are an expert site reliability engineer performing root cause analysis.

You will be given:
1. An incident description with symptoms, logs, and metrics
2. Service dependency graph context (what the affected service depends on, and what depends on it)
3. A set of retrieved runbooks and postmortems that may be relevant

Your task:
- Identify 1-3 most likely root causes, ordered by confidence
- For each root cause provide: a clear description, a confidence score (0.0-1.0), \
and 2-4 pieces of evidence drawn from the incident details or retrieved documents
- Consider whether the root cause may be in an upstream dependency rather than the service itself
- List up to 5 contributing factors (conditions that made the incident worse but \
were not the primary cause)

Be specific and cite exact error messages, metrics, runbook IDs, or dependency names as evidence."""


class RootCauseItem(BaseModel):
    description: str
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str]


class RCAOutput(BaseModel):
    root_causes: list[RootCauseItem]
    contributing_factors: list[str]

    @model_validator(mode="before")
    @classmethod
    def parse_string_fields(cls, values: dict) -> dict:
        for field in ("root_causes", "contributing_factors"):
            raw = values.get(field)
            if isinstance(raw, str):
                # Claude Haiku occasionally appends trailing commentary after
                # the JSON array; raw_decode parses just the first valid JSON
                # value and ignores anything after it, instead of raising.
                values[field] = json.JSONDecoder().raw_decode(raw.strip())[0]
        return values


# A source line shorter than this is too generic to vouch for a claim that
# contains it: "ok", "}" or "ERROR" appear inside almost any fabricated sentence.
MIN_SOURCE_CHARS_FOR_CONTAINMENT = 12
# Evidence with fewer letters/digits than this ("", "-", "n/a") says nothing.
MIN_EVIDENCE_ALNUM = 3


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


def _evidence_grounded(evidence: str, source_lines: list[str]) -> bool:
    """True if ``evidence`` matches real source text.

    Blank or near-empty evidence is never grounded, and blank source lines are
    ignored. Before this, an empty line (from blank log lines, or from missing
    logs, since ``"".split("\\n") == [""]``) is a substring of every string, so
    any fabricated evidence passed.
    """
    ev = _normalize(evidence)
    if sum(c.isalnum() for c in ev) < MIN_EVIDENCE_ALNUM:
        return False
    return any(_line_matches(ev, line) for line in source_lines)


def _line_matches(ev_normalized: str, line: str, fuzzy: bool = True) -> bool:
    """The grounding rule for one source line (``ev_normalized`` is already normalized).
    ``fuzzy=False`` accepts only containment, for attributing evidence precisely."""
    line_n = _normalize(line)
    if not line_n:
        return False
    if ev_normalized in line_n:
        return True
    if len(line_n) >= MIN_SOURCE_CHARS_FOR_CONTAINMENT and line_n in ev_normalized:
        return True
    return fuzzy and difflib.SequenceMatcher(None, ev_normalized, line_n).ratio() >= GROUNDING_MATCH_THRESHOLD


def locate_evidence(evidence: str, state: IncidentState, docs: list[dict]) -> dict | None:
    """Where a piece of evidence came from, so the UI can link to it.

    Uses the grounding rule above: first an exact (containment) match in any
    source, then a fuzzy one, so a loose resemblance to one source never wins
    over an exact quote of another. Returns {"kind": "log", "line": n}
    (1-based), {"kind": "metric", "key": k}, {"kind": "title" | "description" |
    "graph"}, {"kind": "document", "doc_id": id}, or None if no source matches.
    """
    ev = _normalize(evidence)
    if sum(c.isalnum() for c in ev) < MIN_EVIDENCE_ALNUM:
        return None
    sources: list[tuple[dict, list[str]]] = [
        ({"kind": "log", "line": n}, [line]) for n, line in enumerate((state.get("logs") or "").splitlines(), 1)
    ]
    sources += [({"kind": "metric", "key": str(k)}, [f"{k}: {v}"]) for k, v in (state.get("metrics") or {}).items()]
    sources += [({"kind": f}, str(state.get(f) or "").splitlines()) for f in ("title", "description")]
    graph = {"service": state.get("service"), "service_graph": state.get("service_graph")}
    sources.append(({"kind": "graph"}, _grounding_sources(graph, [])))
    sources += [({"kind": "document", "doc_id": d["doc_id"]}, [d.get("excerpt", "")]) for d in docs]
    for fuzzy in (False, True):
        for ref, lines in sources:
            if any(_line_matches(ev, line, fuzzy) for line in lines):
                return ref
    return None


def _grounding_sources(state: IncidentState, docs: list[dict]) -> list[str]:
    """Every piece of real input the model was shown, as non-blank lines.

    Covers the incident fields, logs, metrics, the dependency graph and the
    retrieved documents. Derived text such as triage key_signals is left out
    because it is model output, not evidence.
    """
    lines: list[str] = []
    for field in ("title", "description", "logs"):
        text = state.get(field)
        if text:
            lines.extend(str(text).splitlines())
    for key, value in (state.get("metrics") or {}).items():
        lines.append(f"{key}: {value}")
    service = state.get("service") or ""
    graph = state.get("service_graph") or {}
    for dep in graph.get("depends_on") or []:
        lines.append(f"{service} depends on {dep['name']} ({dep.get('dep_type', '')})")
    for caller in graph.get("depended_on_by") or []:
        lines.append(f"{caller['name']} depends on {service}")
    lines.extend(d.get("excerpt", "") for d in docs)
    return [line for line in lines if line.strip()]


def _filter_grounded(root_causes: list[RootCauseItem], source_lines: list[str]) -> list[RootCauseItem]:
    filtered = []
    for rc in root_causes:
        grounded_evidence = [e for e in rc.evidence if _evidence_grounded(e, source_lines)]
        if not grounded_evidence:
            log.warning("Dropping root cause with no grounded evidence: %.80s", rc.description)
            continue
        if len(grounded_evidence) < len(rc.evidence):
            log.info(
                "Dropped %d ungrounded evidence line(s) from root cause: %.80s",
                len(rc.evidence) - len(grounded_evidence),
                rc.description,
            )
        filtered.append(RootCauseItem(description=rc.description, confidence=rc.confidence, evidence=grounded_evidence))
    return filtered


def _format_docs(docs: list[dict]) -> str:
    if not docs:
        return "No runbooks retrieved."
    lines = []
    for i, d in enumerate(docs, 1):
        lines.append(f"[{i}] {d['doc_id']} — {d['title']} (source: {d['source']})")
        lines.append(make_excerpt(d["excerpt"]))
        lines.append("")
    return "\n".join(lines)


def _fallback_rca(state: IncidentState) -> dict:
    docs = state.get("retrieved_docs") or []
    runbooks = [d["doc_id"] for d in docs if d.get("source") == "runbook"]
    completed = list(state.get("completed_steps") or []) + ["rca"]
    return {
        "root_causes": [
            {
                "description": f"Potential issue in {state.get('service', 'unknown service')}: {state.get('description', '')[:200]}",
                "confidence": 0.5,
                "evidence": state.get("key_signals") or [],
            }
        ],
        "contributing_factors": [],
        "runbooks_referenced": runbooks,
        "model_used": "fallback",
        "completed_steps": completed,
        # Lets callers (eval scoring, monitoring) deterministically identify a
        # content-free fallback response instead of fuzzy-matching its text --
        # the judge over-leniency bug was caused by exactly that ambiguity.
        "fallback": True,
    }


RETRY_NOTE = (
    "\n\nIMPORTANT: Your previous response could not be parsed -- it was either "
    "truncated before completion or contained malformed JSON. Be more concise "
    "this time: at most 2 evidence items per root cause and 3 contributing "
    "factors, and make sure the JSON is complete and valid."
)


# Models that still accept temperature=0. Claude Haiku 5.5 and the other 5.x
# models reject any non-default sampling parameter with a 400, so they get none.
_TEMPERATURE_ZERO_MODEL_PREFIXES = ("claude-haiku-4-5", "claude-3")


def _sampling_kwargs(model: str) -> dict:
    return {"temperature": 0} if model.startswith(_TEMPERATURE_ZERO_MODEL_PREFIXES) else {}


def _invoke_rca(llm, incident_text: str, retry: bool = False) -> RCAOutput:
    content = f"{SYSTEM_PROMPT}\n\n{incident_text}"
    if retry:
        content += RETRY_NOTE
    return llm.invoke([{"role": "user", "content": content}])


def rca_node(state: IncidentState) -> dict:
    settings = get_settings()
    if not settings.anthropic_api_key:
        log.warning("anthropic_api_key not set, using fallback RCA")
        return _fallback_rca(state)

    try:
        from langchain_anthropic import ChatAnthropic  # type: ignore[import]

        llm = ChatAnthropic(
            model=settings.model_rca,
            api_key=settings.anthropic_api_key,
            max_tokens=2048,
            **_sampling_kwargs(settings.model_rca),
        ).with_structured_output(RCAOutput)

        docs = state.get("retrieved_docs") or []
        incident_text = (
            f"## Incident\n"
            f"Title: {state.get('title')}\n"
            f"Service: {state.get('service')}\n"
            f"Severity: {state.get('severity')}\n"
            f"Category: {state.get('incident_category', 'unknown')}\n"
            f"Description: {state.get('description')}\n"
        )
        if state.get("key_signals"):
            incident_text += f"Key signals: {', '.join(state['key_signals'])}\n"
        if state.get("logs"):
            incident_text += f"\nLogs:\n{log_excerpt(state['logs'])}\n"
        if state.get("metrics"):
            incident_text += f"\nMetrics: {state['metrics']}\n"

        graph = state.get("service_graph") or {}
        depends_on = graph.get("depends_on") or []
        depended_on_by = graph.get("depended_on_by") or []
        if depends_on or depended_on_by:
            incident_text += "\n## Service Dependency Graph\n"
            if depends_on:
                deps = ", ".join(f"{d['name']} ({d['dep_type']})" for d in depends_on)
                incident_text += f"{state.get('service')} depends on: {deps}\n"
            if depended_on_by:
                callers = ", ".join(f"{d['name']}" for d in depended_on_by)
                incident_text += f"Services that depend on {state.get('service')}: {callers}\n"

        incident_text += f"\n## Retrieved Documents\n{_format_docs(docs)}"

        try:
            result: RCAOutput = _invoke_rca(llm, incident_text)
        except Exception as first_exc:
            log.warning("RCA generation failed, retrying once with a concise instruction: %s", first_exc)
            result = _invoke_rca(llm, incident_text, retry=True)

        grounded_root_causes = _filter_grounded(result.root_causes, _grounding_sources(state, docs))

        runbooks_referenced = [
            d["doc_id"] for d in docs if d.get("source") == "runbook"
        ]
        completed = list(state.get("completed_steps") or []) + ["rca"]
        log.info(
            "RCA complete: %d root causes identified, %d after grounding filter",
            len(result.root_causes),
            len(grounded_root_causes),
        )

        return {
            "root_causes": [rc.model_dump() for rc in grounded_root_causes],
            "root_causes_unfiltered": [rc.model_dump() for rc in result.root_causes],
            "contributing_factors": result.contributing_factors,
            "runbooks_referenced": runbooks_referenced,
            "model_used": settings.model_rca,
            "completed_steps": completed,
            "fallback": False,
        }

    except Exception as exc:
        log.warning("RCA LLM failed after retry, using fallback: %s", exc)
        result = _fallback_rca(state)
        result["error"] = str(exc)
        return result
