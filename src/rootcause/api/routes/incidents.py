import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from rootcause.api.schemas.incident import (
    AnalysisResult,
    AnalysisStatus,
    FeedbackItem,
    FeedbackRequest,
    IncidentListItem,
    IncidentRequest,
    IncidentResponse,
    JobInfo,
    RetrievedDoc,
    RootCause,
    StepProgress,
)
from rootcause.core.logging import get_logger
from rootcause.core.security import require_api_key
from rootcause.db.models import AnalysisJob, Feedback, Incident
from rootcause.db.postgres import get_session
from rootcause.jobs import queue

router = APIRouter(prefix="/incidents", tags=["incidents"])
logger = get_logger(__name__)


def _to_result(incident: Incident, job: AnalysisJob | None, feedback: list[Feedback]) -> AnalysisResult:
    root_causes = [
        RootCause(
            description=rc["description"],
            confidence=rc["confidence"],
            evidence=rc.get("evidence") or [],
            evidence_refs=rc.get("evidence_refs") or [],
        )
        for rc in (incident.root_causes or [])
    ]
    return AnalysisResult(
        incident_id=incident.id,
        status=AnalysisStatus(incident.status),
        created_at=incident.created_at,
        completed_at=incident.completed_at,
        title=incident.title,
        description=incident.description,
        service=incident.service,
        severity=incident.severity,
        logs=incident.logs,
        metrics=incident.metrics,
        root_causes=root_causes,
        contributing_factors=incident.contributing_factors or [],
        remediation_steps=incident.remediation_steps or [],
        summary=incident.summary,
        runbooks_referenced=incident.runbooks_referenced or [],
        model_used=incident.model_used,
        retrieved_docs=[RetrievedDoc(**d) for d in (incident.retrieved_docs or [])],
        progress=[StepProgress(**p) for p in (job.progress if job else None) or queue.initial_progress()],
        job=JobInfo(
            status=job.status, attempts=job.attempts, max_attempts=job.max_attempts, last_error=job.last_error
        )
        if job
        else None,
        feedback=[
            FeedbackItem(target=f.target, index=f.target_index, rating=f.rating, comment=f.comment) for f in feedback
        ],
    )


async def _load(incident_id: uuid.UUID) -> AnalysisResult:
    async with get_session() as session:
        incident = await session.get(Incident, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        job = await queue.latest_job(session, incident_id)
        feedback = (
            (await session.execute(select(Feedback).where(Feedback.incident_id == incident_id))).scalars().all()
        )
        return _to_result(incident, job, list(feedback))


@router.get("/", response_model=list[IncidentListItem], dependencies=[Depends(require_api_key)])
async def list_incidents(limit: int = Query(default=20, ge=1, le=100)) -> list[IncidentListItem]:
    async with get_session() as session:
        stmt = select(Incident).order_by(Incident.created_at.desc()).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
    return [
        IncidentListItem(
            incident_id=row.id,
            title=row.title,
            service=row.service,
            severity=row.severity,
            status=AnalysisStatus(row.status),
            created_at=row.created_at,
            completed_at=row.completed_at,
        )
        for row in rows
    ]


@router.post("/analyze", response_model=IncidentResponse, status_code=202, dependencies=[Depends(require_api_key)])
async def analyze_incident(request: IncidentRequest) -> IncidentResponse:
    """Store the incident and queue its analysis; a worker picks the job up."""
    incident_id = uuid.uuid4()
    now = datetime.now(UTC)

    async with get_session() as session:
        session.add(
            Incident(
                id=incident_id,
                title=request.title,
                description=request.description,
                service=request.service,
                severity=request.severity.value,
                started_at=request.started_at,
                resolved_at=request.resolved_at,
                logs=request.logs,
                metrics=request.metrics,
                labels=request.labels,
                status=AnalysisStatus.queued,
                created_at=now,
            )
        )
        await session.flush()  # the job's foreign key needs the incident row first
        await queue.enqueue(session, incident_id)

    logger.info("incident_queued", incident_id=str(incident_id), service=request.service, severity=request.severity)
    return IncidentResponse(
        incident_id=incident_id,
        status=AnalysisStatus.queued,
        created_at=now,
        message="Incident queued for analysis. Poll GET /incidents/{incident_id} for progress and results.",
    )


@router.get("/{incident_id}", response_model=AnalysisResult, dependencies=[Depends(require_api_key)])
async def get_incident(incident_id: uuid.UUID) -> AnalysisResult:
    return await _load(incident_id)


@router.post(
    "/{incident_id}/feedback", response_model=list[FeedbackItem], dependencies=[Depends(require_api_key)]
)
async def give_feedback(incident_id: uuid.UUID, request: FeedbackRequest) -> list[FeedbackItem]:
    """Thumbs up/down on the analysis, one root cause or one remediation step.
    One vote per part: a new vote replaces the old one; "clear" removes it."""
    index = -1 if request.target == "overall" else request.index
    if request.target != "overall" and index < 0:
        raise HTTPException(status_code=422, detail="index is required for root_cause and remediation feedback")
    async with get_session() as session:
        if await session.get(Incident, incident_id) is None:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        where = (Feedback.incident_id == incident_id, Feedback.target == request.target, Feedback.target_index == index)
        if request.rating == "clear":
            await session.execute(delete(Feedback).where(*where))
        else:
            now = datetime.now(UTC)
            stmt = insert(Feedback).values(
                id=uuid.uuid4(),
                incident_id=incident_id,
                target=request.target,
                target_index=index,
                rating=request.rating,
                comment=request.comment,
                created_at=now,
                updated_at=now,
            )
            await session.execute(
                stmt.on_conflict_do_update(
                    constraint="uq_feedback_target",
                    set_={"rating": request.rating, "comment": request.comment, "updated_at": now},
                )
            )
        rows = (await session.execute(select(Feedback).where(Feedback.incident_id == incident_id))).scalars().all()
    logger.info("feedback_recorded", incident_id=str(incident_id), target=request.target, rating=request.rating)
    return [FeedbackItem(target=f.target, index=f.target_index, rating=f.rating, comment=f.comment) for f in rows]
