"""A job queue in a Postgres table (analysis_jobs).

Workers claim the oldest runnable job with ``FOR UPDATE SKIP LOCKED``, so any
number of workers can share the table without taking the same job twice. A
claim is a lease (``locked_until``): the worker extends it as it makes progress,
and if the worker dies the lease runs out and the job becomes claimable again.
That is what lets a job survive a restart.

Every write after the claim is fenced on ``locked_by``: a worker whose lease
expired and was taken over cannot overwrite the new owner's results.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from rootcause.db.models import AnalysisJob
from rootcause.db.postgres import get_session

LEASE_SECONDS = 300
# Seconds before attempt n+1 after attempt n fails: 10, 40, 90, ...
RETRY_BACKOFF_SECONDS = 10

PIPELINE_STEPS = ("triage", "retrieval", "rca", "remediation")


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    incident_id: uuid.UUID
    attempts: int
    max_attempts: int


def initial_progress() -> list[dict]:
    return [{"step": step, "status": "pending"} for step in PIPELINE_STEPS]


async def enqueue(session: AsyncSession, incident_id: uuid.UUID, max_attempts: int = 3) -> AnalysisJob:
    """Add a job in the caller's transaction, so the incident and its job commit together."""
    job = AnalysisJob(
        id=uuid.uuid4(),
        incident_id=incident_id,
        status="queued",
        attempts=0,
        max_attempts=max_attempts,
        progress=initial_progress(),
    )
    session.add(job)
    return job


_CLAIM_SQL = text(
    """
    UPDATE analysis_jobs AS j
       SET status = 'running',
           attempts = j.attempts + 1,
           locked_by = :worker,
           locked_until = now() + make_interval(secs => :lease),
           started_at = now(),
           finished_at = NULL,
           progress = CAST(:progress AS JSON)
     WHERE j.id = (
           SELECT id FROM analysis_jobs
            WHERE (status = 'queued' AND run_after <= now())
               OR (status = 'running' AND locked_until < now())
            ORDER BY created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1)
    RETURNING j.id, j.incident_id, j.attempts, j.max_attempts
    """
)


async def claim_next(worker_id: str, lease_seconds: int = LEASE_SECONDS) -> ClaimedJob | None:
    """Take the oldest runnable job, or a running one whose lease expired."""
    async with get_session() as session:
        row = (
            await session.execute(
                _CLAIM_SQL,
                {"worker": worker_id, "lease": lease_seconds, "progress": json.dumps(initial_progress())},
            )
        ).first()
    if row is None:
        return None
    return ClaimedJob(id=row.id, incident_id=row.incident_id, attempts=row.attempts, max_attempts=row.max_attempts)


async def _owned(session: AsyncSession, job_id: uuid.UUID, worker_id: str) -> AnalysisJob | None:
    job = await session.get(AnalysisJob, job_id, with_for_update=True)
    if job is None or job.locked_by != worker_id or job.status != "running":
        return None
    return job


async def heartbeat(
    job_id: uuid.UUID, worker_id: str, progress: list[dict] | None = None, lease_seconds: int = LEASE_SECONDS
) -> bool:
    """Extend the lease (and store progress). False if this worker no longer owns the job."""
    async with get_session() as session:
        job = await _owned(session, job_id, worker_id)
        if job is None:
            return False
        job.locked_until = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        if progress is not None:
            job.progress = progress
    return True


async def complete_in(session: AsyncSession, job_id: uuid.UUID, worker_id: str, progress: list[dict]) -> bool:
    """Mark the job done inside the caller's transaction, so the results the caller
    writes in the same session commit only if this worker still owns the job."""
    job = await _owned(session, job_id, worker_id)
    if job is None:
        return False
    job.status = "done"
    job.finished_at = datetime.now(UTC)
    job.locked_by = None
    job.locked_until = None
    job.last_error = None
    job.progress = progress
    return True


async def fail_in(
    session: AsyncSession, job_id: uuid.UUID, worker_id: str, error: str, progress: list[dict]
) -> str | None:
    """Record a failed attempt in the caller's transaction. Returns "queued" (will
    retry), "failed" (gave up), or None if this worker no longer owns the job."""
    job = await _owned(session, job_id, worker_id)
    if job is None:
        return None
    job.last_error = error[:4000]
    job.progress = progress
    job.locked_by = None
    job.locked_until = None
    if job.attempts < job.max_attempts:
        job.status = "queued"
        job.run_after = datetime.now(UTC) + timedelta(seconds=RETRY_BACKOFF_SECONDS * job.attempts**2)
    else:
        job.status = "failed"
        job.finished_at = datetime.now(UTC)
    return job.status


async def release(job_id: uuid.UUID, worker_id: str) -> bool:
    """Give a job back without counting the attempt (graceful shutdown)."""
    async with get_session() as session:
        job = await _owned(session, job_id, worker_id)
        if job is None:
            return False
        job.status = "queued"
        job.attempts = max(0, job.attempts - 1)
        job.locked_by = None
        job.locked_until = None
        job.run_after = datetime.now(UTC)
        job.progress = initial_progress()
    return True


async def latest_job(session: AsyncSession, incident_id: uuid.UUID) -> AnalysisJob | None:
    stmt = (
        select(AnalysisJob)
        .where(AnalysisJob.incident_id == incident_id)
        .order_by(AnalysisJob.created_at.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalars().first()
