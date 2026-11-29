"""
LangGraph multi-agent graph — star topology.

Coordinator routes to workers; workers never communicate directly.

Flow:
  START → coordinator → triage → coordinator
                      → retrieval → coordinator
                      → rca → coordinator
                      → remediation → coordinator → END
"""
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.graph import END, StateGraph  # type: ignore[import]

from rootcause.agents.rca import rca_node
from rootcause.agents.remediation import remediation_node
from rootcause.agents.retrieval import retrieval_node
from rootcause.agents.state import IncidentState
from rootcause.agents.triage import triage_node
from rootcause.core.logging import get_logger
from rootcause.core.telemetry import get_langfuse_callback

log = get_logger(__name__)

_PIPELINE = ["triage", "retrieval", "rca", "remediation"]


def coordinator_node(state: IncidentState) -> dict:
    """Decide which worker to invoke next, or signal completion."""
    completed = set(state.get("completed_steps") or [])
    for step in _PIPELINE:
        if step not in completed:
            return {"next_worker": step}
    return {"next_worker": "done"}


def _route(state: IncidentState) -> str:
    return state.get("next_worker", "done")


def _build_graph() -> Any:
    g = StateGraph(IncidentState)

    g.add_node("coordinator", coordinator_node)
    g.add_node("triage", triage_node)
    g.add_node("retrieval", retrieval_node)
    g.add_node("rca", rca_node)
    g.add_node("remediation", remediation_node)

    g.set_entry_point("coordinator")
    g.add_conditional_edges(
        "coordinator",
        _route,
        {
            "triage": "triage",
            "retrieval": "retrieval",
            "rca": "rca",
            "remediation": "remediation",
            "done": END,
        },
    )
    for worker in _PIPELINE:
        g.add_edge(worker, "coordinator")

    return g.compile()


_graph = _build_graph()


StepCallback = Callable[[str, str, IncidentState], Awaitable[None]]


def step_detail(step: str, state: IncidentState) -> str:
    """One line describing what a finished step produced, for the progress view."""
    if step == "triage":
        return f"category: {state.get('incident_category') or 'unknown'}"
    if step == "retrieval":
        docs = state.get("retrieved_docs") or []
        deps = len((state.get("service_graph") or {}).get("depends_on") or [])
        return f"{len(docs)} document{'s' if len(docs) != 1 else ''}, {deps} dependencies"
    if step == "rca":
        n = len(state.get("root_causes") or [])
        return f"{n} hypothes{'es' if n != 1 else 'is'}" + (" (fallback)" if state.get("fallback") else "")
    if step == "remediation":
        n = len(state.get("remediation_steps") or [])
        return f"{n} step{'s' if n != 1 else ''}"
    return ""


async def run_analysis(
    incident_id: uuid.UUID,
    title: str,
    description: str,
    service: str,
    severity: str,
    logs: str | None = None,
    metrics: dict | None = None,
    on_step: StepCallback | None = None,
) -> IncidentState:
    """Run the full analysis pipeline and return the final state.

    ``on_step(step, "running" | "done", state)`` is awaited as each pipeline
    step starts and finishes, for live progress."""
    initial: IncidentState = {
        "incident_id": str(incident_id),
        "title": title,
        "description": description,
        "service": service,
        "severity": severity,
        "logs": logs,
        "metrics": metrics,
        "next_worker": "",
        "completed_steps": [],
        "incident_category": "",
        "key_signals": [],
        "search_query": "",
        "retrieved_docs": [],
        "service_graph": {"depends_on": [], "depended_on_by": []},
        "root_causes": [],
        "contributing_factors": [],
        "remediation_steps": [],
        "summary": "",
        "runbooks_referenced": [],
        "model_used": "",
        "error": None,
    }

    callbacks = []
    cb = get_langfuse_callback(session_id=str(incident_id))
    if cb:
        callbacks.append(cb)

    log.info("analysis_started", incident_id=str(incident_id), service=service)
    invoke_config = {"callbacks": callbacks} if callbacks else {}
    final: IncidentState = initial
    done: set[str] = set()
    running: str | None = None
    # stream_mode="values" yields the full state after every node, so a new
    # next_worker marks a step started and a new completed_steps entry marks it done.
    async for state in _graph.astream(initial, config=invoke_config, stream_mode="values"):
        final = state
        if on_step is None:
            continue
        for step in state.get("completed_steps") or []:
            if step not in done:
                done.add(step)
                await on_step(step, "done", state)
        nxt = state.get("next_worker")
        if nxt in _PIPELINE and nxt not in done and nxt != running:
            running = nxt
            await on_step(nxt, "running", state)
    log.info(
        "analysis_complete",
        incident_id=str(incident_id),
        root_causes=len(final.get("root_causes") or []),
        steps=len(final.get("remediation_steps") or []),
    )
    return final
