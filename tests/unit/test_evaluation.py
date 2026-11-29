"""Unit tests for the Phase 2 evaluation harness (no API calls)."""
import types

import pytest

from rootcause.evaluation.datasets import (
    assign_incident_splits,
    assign_retrieval_splits,
    incident_log_text,
    validate_incident,
)
from rootcause.evaluation.metrics import (
    apply_floor,
    bootstrap_ci,
    paired_sign_flip_p,
    percentile,
    recall_at_k,
    reciprocal_rank,
)
from rootcause.evaluation.pipeline import EMPTY_GRAPH, run_config, steps_for
from rootcause.evaluation.pricing import price_for, usage_cost
from rootcause.evaluation.remediation_judge import _fit, format_judge_input, remediation_verdict
from rootcause.evaluation.scoring import (
    api_failure,
    evidence_precision,
    judge_root_causes,
    plan_checks,
)

# ── metrics ──────────────────────────────────────────────────────────────────


def test_recall_and_reciprocal_rank():
    ranked = ["RB-003", "RB-001", "RB-002"]
    assert recall_at_k(ranked, ["RB-001"], 1) == 0.0
    assert recall_at_k(ranked, ["RB-001"], 3) == 1.0
    assert recall_at_k(ranked, ["RB-009", "RB-003"], 1) == 1.0  # any expected doc counts
    assert reciprocal_rank(ranked, ["RB-001"]) == 0.5
    assert reciprocal_rank(ranked, ["RB-009"]) == 0.0
    assert recall_at_k([], ["RB-001"], 3) == 0.0


def test_percentile_nearest_rank():
    values = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert percentile(values, 50) == 50
    assert percentile(values, 90) == 90
    assert percentile([], 50) is None


def test_bootstrap_ci_is_deterministic_and_brackets_the_mean():
    values = [0.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0, 0.0]
    lo, hi = bootstrap_ci(values)
    assert bootstrap_ci(values) == (lo, hi)
    assert lo <= sum(values) / len(values) <= hi
    assert bootstrap_ci([1.0, 1.0]) == (1.0, 1.0)


# ── pricing ──────────────────────────────────────────────────────────────────


def test_price_for_matches_dated_model_ids():
    assert price_for("claude-haiku-4-5-20251001") == (1.00, 5.00)
    assert price_for("claude-haiku-5-5") == (0.10, 0.50)
    assert price_for("gpt-4o-mini-2024-07-18") == (0.15, 0.60)
    assert price_for("gpt-4o-2024-08-06") == (2.50, 10.00)  # not mistaken for gpt-4o-mini
    assert price_for("some-new-model") is None


def test_usage_cost_reports_unpriced_models():
    usage = {
        "claude-haiku-4-5-20251001": {"input_tokens": 1_000_000, "output_tokens": 100_000},
        "mystery-model": {"input_tokens": 5, "output_tokens": 5},
    }
    cost, unpriced = usage_cost(usage)
    assert cost == pytest.approx(1.00 + 0.50)
    assert unpriced == ["mystery-model"]


# ── Cohere rate limiting ─────────────────────────────────────────────────────


class _FakeClock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def test_limiter_waits_once_the_window_is_full():
    from rootcause.evaluation.cohere_limit import SlidingWindowLimiter

    fake = _FakeClock()
    limiter = SlidingWindowLimiter(max_calls=3, window_s=60, clock=fake.clock, sleep=fake.sleep)
    for _ in range(3):
        limiter.acquire()
    assert fake.slept == []
    limiter.acquire()  # 4th call in the same minute must wait for the window
    assert len(fake.slept) == 1 and 59 < fake.slept[0] <= 61


def test_wrapped_call_retries_on_429_then_succeeds():
    from rootcause.evaluation.cohere_limit import SlidingWindowLimiter, _wrap

    class TooManyRequestsError(Exception):
        status_code = 429

    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise TooManyRequestsError()
        return "ok"

    fake = _FakeClock()
    limiter = SlidingWindowLimiter(100, clock=fake.clock, sleep=fake.sleep)
    wrapped = _wrap(flaky, limiter, retries=4, retry_wait_s=20, sleep=fake.sleep)
    assert wrapped() == "ok"
    assert len(attempts) == 3
    assert fake.slept == [20, 20]


def test_wrapped_call_does_not_retry_other_errors():
    from rootcause.evaluation.cohere_limit import SlidingWindowLimiter, _wrap

    def broken():
        raise ValueError("bad request")

    fake = _FakeClock()
    wrapped = _wrap(broken, SlidingWindowLimiter(100, clock=fake.clock, sleep=fake.sleep), 4, 20, fake.sleep)
    with pytest.raises(ValueError):
        wrapped()
    assert fake.slept == []


# ── remediation judge rule ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "covered,wrong,expected",
    [
        ([True, True], [False], "correct"),
        ([True, True], [True], "partial"),  # right fix plus a harmful step
        ([True, False], [False], "partial"),
        ([False, False], [False], "incorrect"),
        ([False, False], [True], "incorrect"),
    ],
)
def test_remediation_verdict_rule(covered, wrong, expected):
    assert remediation_verdict(covered, wrong) == expected


def test_fit_pads_or_trims_judge_lists():
    assert _fit([True], 3) == ([True, False, False], True)
    assert _fit([True, True, True], 2) == ([True, True], True)
    assert _fit([True, False], 2) == ([True, False], False)


# ── datasets ─────────────────────────────────────────────────────────────────


def _incident(**overrides):
    inc = {
        "incident_id": "P2-INC-900", "tier": 2, "category": "db", "service": "cart-service",
        "severity": "high", "alert_title": "Checkout slow", "description": "Checkout p95 is high.",
        "timeline": [{"t": "-10m", "event": "Deploy v2"}], "logs_excerpt": ["cart-service: WARN slow commit"],
        "metrics_snapshot": {"p95_ms": 900}, "requires_graph": True, "relevant_runbooks": ["RB-001"],
        "service_topology": [
            "cart-service -> redis (cache)", "cart-service -> postgres (database)",
            "cart-service -> payment-service (service)",
        ],
        "candidate_causes": [
            {"id": "a", "label": "A", "is_correct": True, "mechanism": "m"},
            {"id": "b", "label": "B", "is_correct": False, "mechanism": "m"},
            {"id": "c", "label": "C", "is_correct": False, "mechanism": "m"},
        ],
        "ground_truth": {
            "root_cause_id": "a", "correct_remediation": "fix",
            "remediation_key_actions": ["x", "y"], "remediation_wrong_actions": ["z"],
        },
    }
    inc.update(overrides)
    return inc


GRAPH = {"cart-service": {"redis (cache)", "postgres (database)", "payment-service (service)"}}


def test_valid_incident_passes():
    assert validate_incident(_incident(), {"RB-001"}, GRAPH) == []


def test_validation_catches_two_correct_candidates():
    inc = _incident()
    inc["candidate_causes"][1]["is_correct"] = True
    assert any("exactly one correct" in e for e in validate_incident(inc, {"RB-001"}, GRAPH))


def test_validation_catches_topology_that_disagrees_with_graph():
    inc = _incident(service_topology=["cart-service -> auth-service (service)"])
    assert any("service_topology" in e for e in validate_incident(inc, {"RB-001"}, GRAPH))


def test_retrieval_split_is_deterministic_and_about_40_percent():
    def make():
        return [
            {"id": f"Q{i:03d}", "expected_docs": [f"RB-{i % 5:03d}"], "difficulty": ("easy", "medium", "hard")[i % 3]}
            for i in range(100)
        ]

    a, b = make(), make()
    assign_retrieval_splits(a)
    assign_retrieval_splits(b)
    assert [q["split"] for q in a] == [q["split"] for q in b]
    assert sum(q["split"] == "test" for q in a) == 40


def test_incident_split_puts_one_of_each_runbook_pair_in_test():
    incidents = [{"incident_id": f"I{i}", "relevant_runbooks": [f"RB-{i // 2:03d}"]} for i in range(10)]
    assign_incident_splits(incidents)
    for rb in {i["relevant_runbooks"][0] for i in incidents}:
        pair = [i["split"] for i in incidents if i["relevant_runbooks"][0] == rb]
        assert sorted(pair) == ["dev", "test"]


def test_incident_split_spreads_graph_incidents_evenly():
    # 16 runbook pairs, each with one graph (tier 3) and one non-graph incident.
    incidents = []
    for p in range(16):
        incidents.append({"incident_id": f"G{p}", "relevant_runbooks": [f"RB-{p:03d}"], "requires_graph": True, "tier": 3})
        incidents.append({"incident_id": f"N{p}", "relevant_runbooks": [f"RB-{p:03d}"], "requires_graph": False, "tier": 1})
    assign_incident_splits(incidents)
    graph_in_test = sum(i["split"] == "test" for i in incidents if i["requires_graph"])
    assert graph_in_test == 8
    assert sum(i["split"] == "test" for i in incidents) == 16


def test_incident_log_text_puts_timeline_before_logs():
    text = incident_log_text(_incident())
    assert text.splitlines() == ["[-10m] Deploy v2", "cart-service: WARN slow commit"]


# ── pipeline configurations ──────────────────────────────────────────────────


def test_bare_llm_skips_triage_and_retrieval():
    assert [name for name, _ in steps_for("bare_llm", _fake_nodes([]))] == ["rca", "remediation"]
    assert [name for name, _ in steps_for("full", _fake_nodes([]))] == ["triage", "retrieval", "rca", "remediation"]
    with pytest.raises(ValueError):
        steps_for("nope")


def _fake_nodes(seen_graphs):
    def triage(state):
        return {"search_query": "q"}

    def retrieval(state):
        return {
            "retrieved_docs": [{"doc_id": "RB-001", "excerpt": "x"}],
            "service_graph": {"depends_on": [{"name": "postgres", "dep_type": "database"}], "depended_on_by": []},
        }

    def rca(state):
        seen_graphs.append(state["service_graph"])
        return {"root_causes": [], "error": "rca fell back"}

    def remediation(state):
        return {"remediation_steps": ["s"]}

    return {"triage": triage, "retrieval": retrieval, "rca": rca, "remediation": remediation}


def test_retrieval_only_hides_the_graph_from_rca_but_full_shows_it():
    seen = []
    run_config(_incident(), "retrieval_only", _fake_nodes(seen))
    run_config(_incident(), "full", _fake_nodes(seen))
    assert seen[0] == EMPTY_GRAPH
    assert seen[1]["depends_on"][0]["name"] == "postgres"


def test_run_config_records_timings_and_per_step_errors():
    out = run_config(_incident(), "full", _fake_nodes([]))
    assert set(out["timings_ms"]) == {"triage", "retrieval", "rca", "remediation", "total"}
    assert out["step_errors"] == {"rca": "rca fell back"}
    assert out["state"]["remediation_steps"] == ["s"]


# ── scoring ──────────────────────────────────────────────────────────────────


def test_evidence_precision_uses_unfiltered_output():
    state = {
        "title": "Checkout slow",
        "description": "",
        "logs": "Lock wait timeout exceeded; try restarting transaction",
        "retrieved_docs": [],
        "root_causes": [],  # the grounding filter dropped everything...
        "root_causes_unfiltered": [  # ...but the model did cite evidence
            {"evidence": ["Lock wait timeout exceeded; try restarting transaction", "redis failover at 09:00"]}
        ],
    }
    assert evidence_precision(state) == {"n_cited": 2, "n_grounded": 1, "precision": 0.5}
    assert evidence_precision({"root_causes": []})["precision"] is None


def test_judge_root_causes_scores_top1_and_top3():
    verdicts = iter(["b", "a"])

    def fake_judge(text, candidates):
        return types.SimpleNamespace(matched_id=next(verdicts), reasoning="r")

    out = judge_root_causes(_incident(), [{"description": "h1"}, {"description": "h2"}], fake_judge)
    assert out["top1_correct"] is False
    assert out["top3_correct"] is True
    assert out["correct_cause_id"] == "a"


def test_published_remediation_judge_prompt_matches_code():
    from pathlib import Path

    from rootcause.evaluation.remediation_judge import REMEDIATION_JUDGE_PROMPT

    doc = (Path(__file__).parents[2] / "docs" / "evaluation-judges.md").read_text(encoding="utf-8")
    assert REMEDIATION_JUDGE_PROMPT in doc


def test_remediation_judge_input_lists_actions_and_plan():
    text = format_judge_input(_incident(), ["do x", "do y"])
    assert "## KEY ACTIONS\n1. x\n2. y" in text
    assert "## WRONG ACTIONS\n1. z" in text
    assert "## Plan under test\n1. do x\n2. do y" in text


def test_apply_floor_keeps_rank_order_and_drops_low_scores():
    assert apply_floor(["A", "B", "C"], [0.9, 0.01, 0.5], 0.05) == ["A", "C"]
    assert apply_floor(["A", "B"], [0.01, 0.02], 0.05) == []
    assert apply_floor(["A", "B"], [0.01, 0.02], 0.0) == ["A", "B"]


def test_production_retriever_defaults_match_experiments_current():
    # "current" in the eval must always mean what production actually runs.
    from rootcause.evaluation.experiments import CURRENT, retriever_settings
    from rootcause.rag.retriever import HybridRetriever

    assert retriever_settings(HybridRetriever()) == CURRENT


def test_every_experiment_pins_every_setting():
    # An entry missing a setting would silently inherit today's production
    # default when re-run, measuring something other than what it recorded.
    from rootcause.evaluation.experiments import EXPERIMENTS, SETTING_NAMES

    for name, settings in EXPERIMENTS.items():
        assert set(settings) == set(SETTING_NAMES), name


def test_apply_experiment_reproduces_phase2_settings_on_todays_retriever():
    from rootcause.evaluation.experiments import EXPERIMENTS, apply_experiment, retriever_settings
    from rootcause.rag.retriever import HybridRetriever

    retriever = HybridRetriever()
    apply_experiment(retriever, "phase2_production")
    assert retriever_settings(retriever) == EXPERIMENTS["phase2_production"]
    assert retriever.runbook_quota is None and retriever.cutoff == "fixed"


# ── remediation comparison helpers ───────────────────────────────────────────


def test_paired_sign_flip_p_separates_a_consistent_gain_from_no_change():
    assert paired_sign_flip_p([]) is None
    assert paired_sign_flip_p([0.0] * 25) == 1.0
    assert paired_sign_flip_p([1.0] * 25) < 0.001
    # Equal gains and losses: no evidence of a difference.
    assert paired_sign_flip_p([1.0, -1.0] * 10) > 0.5
    assert paired_sign_flip_p([0.3, 0.1, -0.2, 0.4], seed=1) == paired_sign_flip_p([0.3, 0.1, -0.2, 0.4], seed=1)


def test_plan_checks_reports_each_check():
    checks = {
        "first_step": {"is a rollback": r"(?i)roll ?back"},
        "required": {"idempotent email": r"(?i)idempot"},
        "forbidden": {"runbook example name": r"rootcause-consumer"},
        "summary_forbidden": {"scaling": r"(?i)scale up"},
    }
    good = plan_checks(checks, ["Roll back to v2.13.4.", "Make the email idempotent."], "Roll back first.")
    assert good == {
        "first step is a rollback": True,
        "has idempotent email": True,
        "no runbook example name": True,
        "summary: no scaling": True,
    }
    bad = plan_checks(checks, ["kubectl scale deployment/rootcause-consumer --replicas=6", "Roll back."], "Scale up the consumers.")
    assert bad == {
        "first step is a rollback": False,
        "has idempotent email": False,
        "no runbook example name": False,
        "summary: no scaling": False,
    }
    assert plan_checks(checks, [])["first step is a rollback"] is False


def test_regression_cases_are_valid_incidents_with_checks():
    from rootcause.evaluation.datasets import load_jsonl
    from rootcause.rag.loader import DATA_DIR, load_corpus

    doc_ids = {d.doc_id for d in load_corpus()}
    cases = load_jsonl(DATA_DIR / "eval" / "remediation" / "cases.jsonl")
    assert cases
    for case in cases:
        # Not in the seeded graph, so validate without graph edges.
        assert validate_incident({**case, "requires_graph": False}, doc_ids, {}) == []
        assert case["split"] == "case"
        assert plan_checks(case["remediation_checks"], ["x"], "")  # every regex compiles


@pytest.mark.parametrize("step_errors, judge_error, failed_step", [
    ({"rca": "Connection error.", "remediation": "Connection error."}, "Connection error.", "rca"),
    ({}, "Error code: 400 - {'error': {'message': 'You have reached your specified API usage limits.'}}",
     "remediation_judge"),
    ({"triage": "Error code: 429 - rate_limit_error"}, None, "triage"),
    ({"rca": "Error code: 529 - overloaded_error"}, None, "rca"),
])
def test_api_failure_flags_outages(step_errors, judge_error, failed_step):
    assert api_failure(step_errors, judge_error).startswith(f"{failed_step}: ")


def test_api_failure_ignores_model_output_errors():
    """A malformed structured output from the model is the system's own failure:
    it stays a scored run, not an infrastructure error."""
    parse_error = "1 validation error for RCAOutput\n  Value error, Unterminated string starting at: line 1"
    assert api_failure({"rca": parse_error}) is None
    assert api_failure({}, None) is None
    assert api_failure(None) is None
