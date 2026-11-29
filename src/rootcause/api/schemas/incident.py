import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

# Uploaded log files can be large; the LLM steps see an excerpt (agents/logs.py).
MAX_LOG_CHARS = 1_000_000


class Severity(StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


class AnalysisStatus(StrEnum):
    queued = "queued"
    processing = "processing"
    complete = "complete"
    failed = "failed"


class IncidentRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    description: str = Field(..., min_length=1, max_length=20_000)
    service: str = Field(..., min_length=1, max_length=200)
    severity: Severity
    started_at: datetime
    resolved_at: datetime | None = None
    logs: str | None = Field(
        default=None, max_length=MAX_LOG_CHARS, description="Raw log lines, pasted or from an uploaded file"
    )
    metrics: dict[str, Any] | None = Field(default=None, description="Key metric values at incident time")
    labels: dict[str, str] = Field(default_factory=dict)


class IncidentResponse(BaseModel):
    incident_id: uuid.UUID
    status: AnalysisStatus
    created_at: datetime
    message: str


class EvidenceRef(BaseModel):
    """Where a piece of evidence came from: a log line, a metric, the incident
    title/description, the dependency graph, or a retrieved document."""

    kind: Literal["log", "metric", "title", "description", "graph", "document"]
    line: int | None = None
    key: str | None = None
    doc_id: str | None = None


class RootCause(BaseModel):
    description: str
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence: list[str]
    # Aligned with ``evidence``; None where no source matched.
    evidence_refs: list[EvidenceRef | None] = []


class StepProgress(BaseModel):
    step: str
    status: Literal["pending", "running", "done", "failed"]
    started_at: datetime | None = None
    finished_at: datetime | None = None
    detail: str | None = None


class RetrievedDoc(BaseModel):
    doc_id: str
    title: str
    source: str
    score: float | None = None
    reranked: bool | None = None


class JobInfo(BaseModel):
    status: Literal["queued", "running", "done", "failed"]
    attempts: int
    max_attempts: int
    last_error: str | None = None


FeedbackTarget = Literal["overall", "root_cause", "remediation"]


class FeedbackItem(BaseModel):
    target: FeedbackTarget
    index: int = -1
    rating: Literal["up", "down"]
    comment: str | None = None


class FeedbackRequest(BaseModel):
    target: FeedbackTarget
    # Which root cause or remediation step (0-based); -1 for the analysis overall.
    index: int = Field(default=-1, ge=-1, le=50)
    rating: Literal["up", "down", "clear"]
    comment: str | None = Field(default=None, max_length=2000)


class AnalysisResult(BaseModel):
    incident_id: uuid.UUID
    status: AnalysisStatus
    created_at: datetime
    completed_at: datetime | None = None
    title: str = ""
    description: str = ""
    service: str = ""
    severity: Severity | None = None
    logs: str | None = None
    metrics: dict[str, Any] | None = None
    root_causes: list[RootCause] = []
    contributing_factors: list[str] = []
    remediation_steps: list[str] = []
    summary: str | None = None
    runbooks_referenced: list[str] = []
    model_used: str | None = None
    retrieved_docs: list[RetrievedDoc] = []
    progress: list[StepProgress] = []
    job: JobInfo | None = None
    feedback: list[FeedbackItem] = []
    featured: bool = False
    # Whether the caller may vote on this analysis (its submitter or the owner).
    can_give_feedback: bool = False


class IncidentListItem(BaseModel):
    incident_id: uuid.UUID
    title: str
    service: str
    severity: Severity
    status: AnalysisStatus
    created_at: datetime
    completed_at: datetime | None = None
    featured: bool = False


class Quota(BaseModel):
    """How many analyses the caller may still start today (None: no limit)."""

    owner: bool
    public_mode: bool
    remaining_for_you: int | None = None
    remaining_today: int | None = None
    limit_per_visitor: int | None = None
    limit_total: int | None = None


class FeaturedRequest(BaseModel):
    featured: bool


class DocumentOut(BaseModel):
    doc_id: str
    title: str
    source: str
    content: str
    metadata: dict[str, Any] = {}


class SampleIncident(BaseModel):
    name: str
    title: str
    description: str
    service: str
    severity: Severity
    logs: str | None = None
    metrics: dict[str, Any] | None = None
