"""How the remediation prompt is built, and the node around it (no API calls)."""
import functools
import sys
import types

import pytest

from rootcause.agents import remediation
from rootcause.agents.remediation import (
    CONFIRMED_CONFIDENCE,
    MAX_DESCRIPTION_CHARS,
    MAX_DOCS,
    MAX_EVIDENCE_CHARS,
    MAX_EVIDENCE_PER_CAUSE,
    MAX_METRICS_CHARS,
    SYSTEM_PROMPT,
    RemediationOutput,
    build_prompt,
    remediation_node,
)
from rootcause.evaluation.datasets import load_jsonl
from rootcause.evaluation.pipeline import initial_state
from rootcause.rag.excerpt import make_excerpt
from rootcause.rag.loader import DATA_DIR, load_corpus

KAFKA_CASE = next(
    c for c in load_jsonl(DATA_DIR / "eval" / "remediation" / "cases.jsonl") if c["incident_id"] == "CASE-KAFKA-001"
)
DEPLOY_EVIDENCE = (
    "[-45m] Deploy: fulfillment-consumer v2.14.0 (previous version v2.13.4); changelog: validate the "
    "shipping address with the addr-verify API before creating each packing task"
)
BATCH_EVIDENCE = "fulfillment-consumer: WARN batch of 500 records processed in 338s"


SECTIONS = ("Incident", "Metrics", "Root Causes", "Less Likely Causes", "Contributing Factors", "Reference Runbooks")


@functools.cache
def _corpus() -> dict:
    return {d.doc_id: d for d in load_corpus()}


def _runbook(doc_id: str) -> dict:
    doc = _corpus()[doc_id]
    return {"doc_id": doc.doc_id, "title": doc.title, "source": doc.source, "excerpt": make_excerpt(doc.content)}


def _kafka_state() -> dict:
    """The Kafka regression case as the remediation node receives it after RCA."""
    state = initial_state(KAFKA_CASE)
    state.update({
        "root_causes": [{
            "description": "v2.14.0 added a synchronous addr-verify call per record, so a 500-record batch "
                           "takes longer than max.poll.interval.ms and the group keeps rebalancing",
            "confidence": 0.9,
            "evidence": [DEPLOY_EVIDENCE, BATCH_EVIDENCE],
        }],
        "contributing_factors": ["Packing emails are not idempotent, so reprocessed records resend them"],
        "retrieved_docs": [_runbook("RB-019")],
    })
    return state


def _section(prompt: str, heading: str) -> str:
    """The body of the prompt's "## <heading>" section, up to the next of SECTIONS
    (runbook text carries "##" headings of its own, so those do not end a section)."""
    starts = [prompt.index(f"## {h}") for h in SECTIONS]
    i = SECTIONS.index(heading)
    end = starts[i + 1] if i + 1 < len(SECTIONS) else len(prompt)
    return prompt[prompt.index("\n", starts[i]) + 1:end]


# ── what the prompt contains ─────────────────────────────────────────────────


def test_prompt_carries_the_incident_description_metrics_and_cited_evidence():
    prompt = build_prompt(_kafka_state())
    # Description: the real topic and the counts that are already in place.
    assert KAFKA_CASE["description"] in _section(prompt, "Incident")
    # Metrics: current values, so "set to its current value" can be avoided.
    metrics = _section(prompt, "Metrics")
    assert "- max_poll_interval_ms: 300000" in metrics
    assert "- orders_placed_partitions: 12" in metrics
    assert "- fulfillment_consumer_replicas: 6" in metrics
    # Root causes with the evidence the RCA cited, including the last good version.
    causes = _section(prompt, "Root Causes")
    assert "(confidence: 90%)" in causes
    assert f"   - {DEPLOY_EVIDENCE}" in causes
    assert f"   - {BATCH_EVIDENCE}" in causes
    assert "Packing emails are not idempotent" in _section(prompt, "Contributing Factors")


def test_runbooks_come_last_and_are_labelled_as_examples():
    prompt = build_prompt(_kafka_state())
    starts = [prompt.index(f"## {h}") for h in SECTIONS]
    assert starts[0] == 0 and starts == sorted(starts)
    header = prompt[starts[-1]:].splitlines()[0]
    assert "examples" in header and "adapt them to this incident" in header
    runbooks = _section(prompt, "Reference Runbooks")
    assert runbooks.startswith("**RB-019** — ")
    # The runbook still arrives whole, remediation steps included.
    assert "kubectl scale deployment/rootcause-consumer --replicas=6" in runbooks


def test_long_description_is_clipped_and_marked():
    state = {**_kafka_state(), "description": "x" * (MAX_DESCRIPTION_CHARS * 3)}
    incident = _section(build_prompt(state), "Incident")
    description = incident.split("Description:\n", 1)[1].strip()
    assert len(description) == MAX_DESCRIPTION_CHARS
    assert description.endswith(" [...]")


def test_multiline_description_keeps_its_lines():
    state = {**_kafka_state(), "description": "Lag rising.\nEmails duplicated."}
    assert "Description:\nLag rising.\nEmails duplicated." in build_prompt(state)


def test_metrics_are_bounded_and_nested_values_shown_as_json():
    metrics = {"checkout_p99_latency_ms": {"before": 220, "after": 1100}}
    metrics.update({f"metric_{i:04d}": i for i in range(2000)})
    section = _section(build_prompt({**_kafka_state(), "metrics": metrics}), "Metrics")
    lines = section.strip().splitlines()
    assert lines[0] == '- checkout_p99_latency_ms: {"before": 220, "after": 1100}'
    assert lines[-1].startswith("- [... ") and lines[-1].endswith(" more metrics omitted]")
    assert len("\n".join(lines[:-1])) <= MAX_METRICS_CHARS
    shown = len(lines) - 1
    assert lines[-1] == f"- [... {len(metrics) - shown} more metrics omitted]"


def test_one_huge_metric_value_is_clipped_not_dropped():
    state = {**_kafka_state(), "metrics": {"raw_dump": "y" * 50_000, "lag": 183400}}
    section = _section(build_prompt(state), "Metrics")
    assert "- raw_dump: yyy" in section and " [...]" in section
    assert "- lag: 183400" in section


def test_evidence_is_capped_per_cause_clipped_and_blank_lines_skipped():
    evidence = ["", "   ", "a " * 400] + [f"line {i}" for i in range(10)]
    state = {**_kafka_state(), "root_causes": [{"description": "cause", "confidence": 0.5, "evidence": evidence}]}
    causes = _section(build_prompt(state), "Root Causes")
    cited = [line for line in causes.splitlines() if line.startswith("   - ")]
    assert len(cited) == MAX_EVIDENCE_PER_CAUSE
    assert len(cited[0]) <= len("   - ") + MAX_EVIDENCE_CHARS and cited[0].endswith(" [...]")
    assert cited[1:] == ["   - line 0", "   - line 1", "   - line 2"]


def test_root_cause_without_confidence_or_evidence_still_renders():
    state = {**_kafka_state(), "root_causes": [{"description": "cause A"}, {"description": "cause B", "evidence": []}]}
    causes = _section(build_prompt(state), "Root Causes")
    assert causes.strip() == "1. (primary) cause A\n2. cause B"


def test_low_confidence_causes_are_listed_apart_as_less_likely():
    state = {**_kafka_state(), "root_causes": [
        {"description": "primary cause", "confidence": 0.9, "evidence": [BATCH_EVIDENCE]},
        {"description": "recent deploy may have changed pooling", "confidence": 0.3, "evidence": ["x"]},
        {"description": "side effect: duplicate emails", "confidence": CONFIRMED_CONFIDENCE, "evidence": []},
    ]}
    prompt = build_prompt(state)
    causes = _section(prompt, "Root Causes")
    assert "1. (primary) primary cause (confidence: 90%)" in causes
    assert "2. side effect: duplicate emails (confidence: 50%)" in causes
    assert causes.count("(primary)") == 1
    assert "recent deploy" not in causes
    assert _section(prompt, "Less Likely Causes").strip() == "- recent deploy may have changed pooling (confidence: 30%)"


def test_top_cause_counts_as_confirmed_even_at_low_confidence():
    state = {**_kafka_state(), "root_causes": [
        {"description": "best guess", "confidence": 0.4, "evidence": []},
        {"description": "weaker guess", "confidence": 0.2, "evidence": []},
    ]}
    prompt = build_prompt(state)
    assert _section(prompt, "Root Causes").strip() == "1. (primary) best guess (confidence: 40%)"
    assert _section(prompt, "Less Likely Causes").strip() == "- weaker guess (confidence: 20%)"


def test_missing_fields_get_explicit_placeholders():
    prompt = build_prompt({})
    assert _section(prompt, "Incident").split("Description:\n", 1)[1].strip() == "None provided."
    assert _section(prompt, "Metrics").strip() == "None provided."
    assert _section(prompt, "Root Causes").strip() == "Root cause undetermined."
    assert _section(prompt, "Less Likely Causes").strip() == "None."
    assert _section(prompt, "Contributing Factors").strip() == "None identified."
    assert _section(prompt, "Reference Runbooks").strip() == "No runbooks retrieved."


def test_at_most_max_docs_documents_are_sent():
    docs = [_runbook(f"RB-{n:03d}") for n in range(1, MAX_DOCS + 3)]
    runbooks = _section(build_prompt({**_kafka_state(), "retrieved_docs": docs}), "Reference Runbooks")
    sent = [line for line in runbooks.splitlines() if line.startswith("**RB-")]
    assert [s.split("**")[1] for s in sent] == [d["doc_id"] for d in docs[:MAX_DOCS]]


def test_system_prompt_states_the_adaptation_rules():
    text = " ".join(SYSTEM_PROMPT.split())
    assert "roll it back or turn it off" in text
    assert "Only the primary root cause (number 1, marked \"primary\") can call for a rollback" in text
    assert "Never roll back or revert a change that only another cause blames, even a confirmed one" in text
    assert "Do not act on the less likely causes" in text
    assert "never guess a version number" in text
    assert "prevent_recurrence: 1-2 steps" in text and "Always give at least one" in text
    assert "unless a confirmed root cause says that this limit is too low for normal load" in text
    assert "never copy an example name or value" in text
    assert "Never recommend setting something to the value it already has" in text
    assert "side effect" in text


# ── the node ─────────────────────────────────────────────────────────────────


class _FakeChat:
    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.messages, self.kwargs = result, exc, None, None

    def with_structured_output(self, schema):
        assert schema is RemediationOutput
        return self

    def invoke(self, messages):
        self.messages = messages
        if self.exc:
            raise self.exc
        return self.result


def _patch_llm(monkeypatch, fake):
    def chat_openai(**kwargs):
        fake.kwargs = kwargs
        return fake

    monkeypatch.setattr(
        remediation, "get_settings",
        lambda: types.SimpleNamespace(openai_api_key="fake-key", model_agents="fake-model"),
    )
    monkeypatch.setitem(sys.modules, "langchain_openai", types.SimpleNamespace(ChatOpenAI=chat_openai))


def _plan(stop=(), fix=(), prevent=(), summary="s") -> RemediationOutput:
    return RemediationOutput(
        stop_impact=list(stop), fix_cause=list(fix), prevent_recurrence=list(prevent), summary=summary,
    )


def test_node_sends_the_system_prompt_and_the_built_prompt(monkeypatch):
    fake = _FakeChat(_plan(["Roll back to v2.13.4."], ["Make the email idempotent."], ["Alert on rebalances."]))
    _patch_llm(monkeypatch, fake)
    state = _kafka_state()
    out = remediation_node(state)
    assert fake.messages == [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_prompt(state)},
    ]
    assert fake.kwargs["model"] == "fake-model" and fake.kwargs["temperature"] == 0
    assert out["remediation_steps"] == ["Roll back to v2.13.4.", "Make the email idempotent.", "Alert on rebalances."]
    assert out["completed_steps"] == ["remediation"]
    assert "error" not in out


def test_plan_parts_join_in_order_capped_per_part_without_blanks():
    plan = _plan(
        stop=[f"stop {i}" for i in range(5)],
        fix=["fix 0", "  ", "fix 1"],
        prevent=[" prevent 0 ", "prevent 1", "prevent 2"],
    )
    assert plan.steps() == [
        "stop 0", "stop 1", "stop 2",  # at most 3
        "fix 0", "fix 1",  # blank dropped
        "prevent 0", "prevent 1",  # at most 2, stripped
    ]


def test_node_falls_back_when_the_plan_is_empty(monkeypatch):
    _patch_llm(monkeypatch, _FakeChat(_plan()))
    out = remediation_node(_kafka_state())
    assert out["error"] == "remediation model returned no steps"
    assert out["remediation_steps"][0].startswith("Scale up consumers")


def test_node_uses_the_runbook_fallback_without_an_openai_key():
    out = remediation_node(_kafka_state())  # conftest blanks OPENAI_API_KEY
    assert out["remediation_steps"][0].startswith("Scale up consumers to match partition count")
    assert out["summary"].startswith("Incident in fulfillment-consumer (high severity). Likely cause: v2.14.0")
    assert out["completed_steps"] == ["remediation"]


@pytest.mark.parametrize("exc", [RuntimeError("rate limited"), ValueError("bad structured output")])
def test_node_falls_back_and_reports_the_error_when_the_llm_fails(monkeypatch, exc):
    _patch_llm(monkeypatch, _FakeChat(exc=exc))
    out = remediation_node(_kafka_state())
    assert out["error"] == str(exc)
    assert out["remediation_steps"][0].startswith("Scale up consumers")
