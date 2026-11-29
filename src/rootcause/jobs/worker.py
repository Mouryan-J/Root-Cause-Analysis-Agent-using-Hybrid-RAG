"""The analysis worker: claims jobs from Postgres and runs the pipeline.

Run with ``python -m rootcause.worker``. Any number of workers can run; each
claims one job at a time. On SIGTERM/SIGINT the worker gives its current job
back to the queue (the attempt is not counted) and exits, so a restart or a
deploy never loses a job; if it is killed outright, the job's lease expires and
another worker (or this one, restarted) takes it again.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
from datetime import UTC, datetime

from rootcause.agents.graph import run_analysis, step_detail
from rootcause.agents.rca import locate_evidence
from rootcause.agents.state import IncidentState
from rootcause.core.logging import configure_logging, get_logger
from rootcause.db.models import Incident
from rootcause.db.postgres import close_postgres, get_session, init_postgres
from rootcause.jobs import queue

log = get_logger(__name__)

POLL_SECONDS = 1.0
JOB_TIMEOUT_SECONDS = 600


class LeaseLost(Exception):
    """Another worker took this job over after our lease expired."""


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def set_step(progress: list[dict], step: str, status: str, detail: str | None = None) -> None:
    for entry in progress:
        if entry["step"] == step:
            entry["status"] = status
            entry["started_at" if status == "running" else "finished_at"] = _now()
            if detail is not None:
                entry["detail"] = detail


def results_for(final: IncidentState) -> dict:
    """The incident's output columns from the final pipeline state, with a source
    link for every piece of evidence (None where no source matches)."""
    docs = final.get("retrieved_docs") or []
    root_causes = []
    for rc in final.get("root_causes") or []:
        evidence = rc.get("evidence") or []
        root_causes.append({**rc, "evidence_refs": [locate_evidence(e, final, docs) for e in evidence]})
    return {
        "root_causes": root_causes,
        "contributing_factors": final.get("contributing_factors") or [],
        "remediation_steps": final.get("remediation_steps") or [],
        "summary": final.get("summary") or "",
        "runbooks_referenced": final.get("runbooks_referenced") or [],
        "model_used": final.get("model_used") or "",
        "retrieved_docs": [
            {k: d.get(k) for k in ("doc_id", "title", "source", "score", "reranked")} for d in docs
        ],
    }


async def process(job: queue.ClaimedJob, wid: str) -> str:
    """Run one claimed job. Returns done, queued (will retry), failed, or lost."""
    async with get_session() as session:
        incident = await session.get(Incident, job.incident_id)
        if incident is None:
            await queue.fail_in(session, job.id, wid, "incident not found", queue.initial_progress())
            return "failed"
        incident.status = "processing"
        fields = {
            "title": incident.title,
            "description": incident.description,
            "service": incident.service,
            "severity": incident.severity,
            "logs": incident.logs,
            "metrics": incident.metrics,
        }

    progress = queue.initial_progress()
    log.info("job_started", job_id=str(job.id), incident_id=str(job.incident_id), attempt=job.attempts)

    async def on_step(step: str, status: str, state: IncidentState) -> None:
        set_step(progress, step, status, step_detail(step, state) if status == "done" else None)
        if not await queue.heartbeat(job.id, wid, progress):
            raise LeaseLost

    try:
        final = await asyncio.wait_for(
            run_analysis(incident_id=job.incident_id, on_step=on_step, **fields), JOB_TIMEOUT_SECONDS
        )
    except LeaseLost:
        log.warning("job_lease_lost", job_id=str(job.id))
        return "lost"
    except Exception as exc:  # noqa: BLE001 - any pipeline error is a failed attempt
        for entry in progress:
            if entry["status"] == "running":
                set_step(progress, entry["step"], "failed", f"{type(exc).__name__}")
        error = f"{type(exc).__name__}: {exc}"
        log.error("job_attempt_failed", job_id=str(job.id), attempt=job.attempts, error=error)
        async with get_session() as session:
            outcome = await queue.fail_in(session, job.id, wid, error, progress)
            incident = await session.get(Incident, job.incident_id)
            if incident is not None and outcome == "failed":
                incident.status = "failed"
                incident.completed_at = datetime.now(UTC)
            elif incident is not None and outcome == "queued":
                incident.status = "queued"
        return outcome or "lost"

    async with get_session() as session:
        if not await queue.complete_in(session, job.id, wid, progress):
            log.warning("job_lease_lost_before_store", job_id=str(job.id))
            return "lost"
        incident = await session.get(Incident, job.incident_id)
        if incident is not None:
            for column, value in results_for(final).items():
                setattr(incident, column, value)
            incident.status = "complete"
            incident.completed_at = datetime.now(UTC)
    log.info("job_done", job_id=str(job.id), incident_id=str(job.incident_id))
    return "done"


async def run(stop: asyncio.Event, poll_seconds: float = POLL_SECONDS) -> None:
    """Claim and process jobs until ``stop`` is set."""
    wid = worker_id()
    log.info("worker_started", worker_id=wid)
    while not stop.is_set():
        job = await queue.claim_next(wid)
        if job is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), poll_seconds)
            continue
        task = asyncio.create_task(process(job, wid))
        stopper = asyncio.create_task(stop.wait())
        await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
        stopper.cancel()
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            released = await queue.release(job.id, wid)
            log.info("job_released_on_shutdown", job_id=str(job.id), released=released)
    log.info("worker_stopped", worker_id=wid)


async def main() -> None:
    configure_logging()
    await init_postgres()
    try:
        from rootcause.db.neo4j_client import init_neo4j

        await init_neo4j()
    except Exception as exc:  # noqa: BLE001 - the graph is optional context
        log.warning("neo4j_unavailable", error=str(exc))
    # Build the search indexes before taking jobs, so the first job is not slow
    # and a broken vector setup shows up in the logs at start.
    from rootcause.rag.retriever import get_retriever

    await asyncio.to_thread(get_retriever()._init)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, AttributeError, ValueError):  # Windows
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    try:
        await run(stop)
    finally:
        await close_postgres()
