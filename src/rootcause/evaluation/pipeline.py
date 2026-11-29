"""Run one incident through one of the three compared configurations.

  bare_llm        RCA and remediation only: no triage, no retrieval, no graph.
  retrieval_only  Triage, retrieval and RCA/remediation, with the graph removed.
  full            The production pipeline: triage, retrieval with graph, RCA,
                  remediation (the same nodes, in the order run_analysis uses).

Every configuration calls the production node functions, so the prompts,
parsing and grounding filter are identical; only the context differs. Each
step is timed and its token usage recorded.
"""
from __future__ import annotations

import time
from collections.abc import Callable

from langchain_core.callbacks import get_usage_metadata_callback

from rootcause.agents.rca import rca_node
from rootcause.agents.remediation import remediation_node
from rootcause.agents.retrieval import retrieval_node
from rootcause.agents.state import IncidentState
from rootcause.agents.triage import triage_node
from rootcause.evaluation.datasets import incident_log_text

CONFIGS = ("bare_llm", "retrieval_only", "full")
EMPTY_GRAPH = {"depends_on": [], "depended_on_by": []}

Node = Callable[[IncidentState], dict]


def initial_state(incident: dict) -> IncidentState:
    return {
        "incident_id": incident["incident_id"],
        "title": incident["alert_title"],
        "description": incident.get("description") or incident["alert_title"],
        "service": incident["service"],
        "severity": incident["severity"],
        "logs": incident_log_text(incident),
        "metrics": incident.get("metrics_snapshot"),
        "completed_steps": [],
        "incident_category": "",
        "key_signals": [],
        "search_query": "",
        "retrieved_docs": [],
        "service_graph": dict(EMPTY_GRAPH),
    }


def steps_for(config: str, nodes: dict[str, Node] | None = None) -> list[tuple[str, Node]]:
    nodes = nodes or {
        "triage": triage_node,
        "retrieval": retrieval_node,
        "rca": rca_node,
        "remediation": remediation_node,
    }
    if config not in CONFIGS:
        raise ValueError(f"unknown config {config!r}; expected one of {CONFIGS}")
    names = ["rca", "remediation"] if config == "bare_llm" else ["triage", "retrieval", "rca", "remediation"]
    return [(name, nodes[name]) for name in names]


def _plain_usage(usage_metadata: dict) -> dict[str, dict]:
    return {
        model: {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)}
        for model, u in usage_metadata.items()
    }


def run_config(incident: dict, config: str, nodes: dict[str, Node] | None = None) -> dict:
    """Run the incident through ``config``; return the final state, timings and usage."""
    state = initial_state(incident)
    timings_ms: dict[str, float] = {}
    usage: dict[str, dict[str, dict]] = {}
    step_errors: dict[str, str] = {}
    for name, node in steps_for(config, nodes):
        start = time.perf_counter()
        with get_usage_metadata_callback() as cb:
            out = node(state)
        timings_ms[name] = round((time.perf_counter() - start) * 1000, 1)
        usage[name] = _plain_usage(cb.usage_metadata)
        # Nodes report a caught failure (and their fallback) in "error"; keep it
        # per step, because the next node's output would overwrite it in state.
        if out.get("error"):
            step_errors[name] = str(out["error"])
        state.update(out)
        if name == "retrieval" and config == "retrieval_only":
            state["service_graph"] = dict(EMPTY_GRAPH)
    timings_ms["total"] = round(sum(timings_ms.values()), 1)
    return {"state": state, "timings_ms": timings_ms, "usage": usage, "step_errors": step_errors}
