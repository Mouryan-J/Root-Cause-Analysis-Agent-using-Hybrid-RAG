"""LangGraph state shared across all agent nodes."""
from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict


class IncidentState(TypedDict, total=False):
    # ── Input ────────────────────────────────────────────────────────────────
    incident_id: str
    title: str
    description: str
    service: str
    severity: str
    logs: str | None
    metrics: dict[str, Any] | None

    # ── Coordinator routing ───────────────────────────────────────────────────
    next_worker: str        # "triage" | "retrieval" | "rca" | "remediation" | "done"
    completed_steps: list[str]

    # ── Triage output ─────────────────────────────────────────────────────────
    incident_category: str
    key_signals: list[str]
    search_query: str

    # ── Retrieval output ──────────────────────────────────────────────────────
    retrieved_docs: list[dict]
    service_graph: dict   # {depends_on: [...], depended_on_by: [...]}

    # ── RCA output ────────────────────────────────────────────────────────────
    root_causes: list[dict]         # [{description, confidence, evidence: []}]
    # What the model returned before the grounding filter; used by the eval
    # to measure evidence precision. Not shown to users.
    root_causes_unfiltered: list[dict]
    contributing_factors: list[str]
    fallback: bool                  # True if rca_node hit its content-free fallback path

    # ── Remediation output ────────────────────────────────────────────────────
    remediation_steps: list[str]
    summary: str
    runbooks_referenced: list[str]

    # ── Metadata ──────────────────────────────────────────────────────────────
    model_used: str
    error: str | None
