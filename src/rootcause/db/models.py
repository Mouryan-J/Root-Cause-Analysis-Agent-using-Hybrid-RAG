import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    # Request fields
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str] = mapped_column(String)
    service: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(50))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    logs: Mapped[str | None] = mapped_column(String, nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    labels: Mapped[dict] = mapped_column(JSON, default=dict)

    # Lifecycle
    status: Mapped[str] = mapped_column(String(50), default="queued")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Analysis output
    root_causes: Mapped[list] = mapped_column(JSON, default=list)
    contributing_factors: Mapped[list] = mapped_column(JSON, default=list)
    remediation_steps: Mapped[list] = mapped_column(JSON, default=list)
    summary: Mapped[str | None] = mapped_column(String, nullable=True)
    runbooks_referenced: Mapped[list] = mapped_column(JSON, default=list)
    model_used: Mapped[str | None] = mapped_column(String, nullable=True)
    # Added in Phase 4 (see MIGRATIONS in db/postgres.py for existing databases).
    retrieved_docs: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Public mode: who submitted it, as keyed hashes (never the raw visitor ID or
    # IP), for "my incidents" and the daily limits; featured incidents are shown
    # to every visitor.
    visitor_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    featured: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class AnalysisJob(Base):
    """One analysis run, claimed by a worker with a lease.

    status: queued -> running -> done | failed. A running job whose lease
    (locked_until) has expired is claimable again, so a job survives the worker
    being killed. A failed attempt goes back to queued until max_attempts.
    """

    __tablename__ = "analysis_jobs"
    __table_args__ = (Index("ix_analysis_jobs_claim", "status", "run_after"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{"step", "status": pending|running|done|failed, "started_at", "finished_at", "detail"}]
    progress: Mapped[list] = mapped_column(JSON, default=list)


class Feedback(Base):
    """Thumbs up/down on one part of an analysis; one vote per part."""

    __tablename__ = "feedback"
    __table_args__ = (UniqueConstraint("incident_id", "target", "target_index", name="uq_feedback_target"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    target: Mapped[str] = mapped_column(String(20))  # overall | root_cause | remediation
    target_index: Mapped[int] = mapped_column(Integer, default=-1)  # -1 for overall
    rating: Mapped[str] = mapped_column(String(10))  # up | down
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
