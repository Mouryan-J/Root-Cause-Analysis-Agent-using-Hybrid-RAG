import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from rootcause.api.schemas.incident import (
    AnalysisResult,
    AnalysisStatus,
    FeaturedRequest,
    FeedbackItem,
    FeedbackRequest,
    IncidentListItem,
    IncidentRequest,
    IncidentResponse,
    JobInfo,
    Quota,
    RetrievedDoc,
    RootCause,
    StepProgress,
)
from rootcause.core.config import get_settings
from rootcause.core.logging import get_logger
from rootcause.core.security import Caller, get_caller, require_owner
from rootcause.db.models import AnalysisJob, Feedback, Incident
from rootcause.db.postgres import get_session
from rootcause.jobs import queue

router = APIRouter(prefix="/incidents", tags=["incidents"])
logger = get_logger(__name__)

# Serializes public submissions while their daily limits are checked, so two
# requests at once cannot both take the last slot.
SUBMIT_LOCK_ID = 727_103
LIMIT_WINDOW = timedelta(hours=24)


def _can_give_feedback(incident: Incident, caller: Caller) -> bool:
    return caller.is_owner or (caller.visitor_hash is not None and incident.visitor_hash == caller.visitor_hash)


def _to_result(incident: Incident, job: AnalysisJob | None, feedback: list[Feedback], caller: Caller) -> AnalysisResult:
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
        featured=bool(incident.featured),
        can_give_feedback=_can_give_feedback(incident, caller),
    )


async def _load(incident_id: uuid.UUID, caller: Caller) -> AnalysisResult:
    async with get_session() as session:
        incident = await session.get(Incident, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        job = await queue.latest_job(session, incident_id)
        feedback = (
            (await session.execute(select(Feedback).where(Feedback.incident_id == incident_id))).scalars().all()
        )
        return _to_result(incident, job, list(feedback), caller)


async def _usage(session, caller: Caller) -> tuple[int, int]:
    """Public submissions in the last 24 hours: (from this IP, from everyone)."""
    since = datetime.now(UTC) - LIMIT_WINDOW
    public = (Incident.created_at >= since, Incident.ip_hash.is_not(None))
    total = (await session.execute(select(func.count()).select_from(Incident).where(*public))).scalar_one()
    mine = (
        await session.execute(
            select(func.count()).select_from(Incident).where(*public, Incident.ip_hash == caller.ip_hash)
        )
    ).scalar_one()
    return mine, total


# Both /incidents and /incidents/: a reverse proxy (the frontend's /api rewrite)
# may drop the trailing slash, and a redirect would point at the internal host.
@router.get("", response_model=list[IncidentListItem])
@router.get("/", response_model=list[IncidentListItem], include_in_schema=False)
async def list_incidents(
    limit: int = Query(default=20, ge=1, le=100), caller: Caller = Depends(get_caller)
) -> list[IncidentListItem]:
    """The owner sees every incident; a public visitor sees their own and the featured ones."""
    async with get_session() as session:
        stmt = select(Incident).order_by(Incident.featured.desc(), Incident.created_at.desc()).limit(limit)
        if not caller.is_owner:
            stmt = stmt.where(or_(Incident.visitor_hash == caller.visitor_hash, Incident.featured.is_(True)))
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
            featured=bool(row.featured),
        )
        for row in rows
    ]


@router.get("/quota", response_model=Quota)
async def get_quota(caller: Caller = Depends(get_caller)) -> Quota:
    settings = get_settings()
    if caller.is_owner:
        return Quota(owner=True, public_mode=settings.public_mode)
    async with get_session() as session:
        mine, total = await _usage(session, caller)
    return Quota(
        owner=False,
        public_mode=True,
        remaining_for_you=max(0, settings.public_daily_limit_per_ip - mine),
        remaining_today=max(0, settings.public_daily_limit_total - total),
        limit_per_visitor=settings.public_daily_limit_per_ip,
        limit_total=settings.public_daily_limit_total,
    )


@router.post("/analyze", response_model=IncidentResponse, status_code=202)
async def analyze_incident(request: IncidentRequest, caller: Caller = Depends(get_caller)) -> IncidentResponse:
    """Store the incident and queue its analysis; a worker picks the job up.
    Public visitors are limited per IP and in total per 24 hours."""
    settings = get_settings()
    incident_id = uuid.uuid4()
    now = datetime.now(UTC)

    async with get_session() as session:
        if not caller.is_owner:
            await session.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": SUBMIT_LOCK_ID})
            mine, total = await _usage(session, caller)
            if total >= settings.public_daily_limit_total:
                raise HTTPException(
                    status_code=429,
                    detail="The demo has reached its limit of analyses for today. Please try again tomorrow.",
                )
            if mine >= settings.public_daily_limit_per_ip:
                n = settings.public_daily_limit_per_ip
                raise HTTPException(
                    status_code=429,
                    detail=f"You have reached the limit of {n} {'analysis' if n == 1 else 'analyses'} per visitor "
                    "for the last 24 hours. Please try again later.",
                )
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
                visitor_hash=caller.visitor_hash,
                ip_hash=caller.ip_hash,
            )
        )
        await session.flush()  # the job's foreign key needs the incident row first
        await queue.enqueue(session, incident_id)

    logger.info(
        "incident_queued", incident_id=str(incident_id), service=request.service, severity=request.severity,
        public=not caller.is_owner,
    )
    return IncidentResponse(
        incident_id=incident_id,
        status=AnalysisStatus.queued,
        created_at=now,
        message="Incident queued for analysis. Poll GET /incidents/{incident_id} for progress and results.",
    )


@router.get("/{incident_id}", response_model=AnalysisResult)
async def get_incident(incident_id: uuid.UUID, caller: Caller = Depends(get_caller)) -> AnalysisResult:
    """Anyone with the (unguessable) link can view an incident; only its
    submitter and the owner can vote on it."""
    return await _load(incident_id, caller)


@router.post("/{incident_id}/featured", response_model=AnalysisResult)
async def set_featured(
    incident_id: uuid.UUID, request: FeaturedRequest, caller: Caller = Depends(require_owner)
) -> AnalysisResult:
    """Owner only: show (or hide) this incident in every visitor's history."""
    async with get_session() as session:
        incident = await session.get(Incident, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        incident.featured = request.featured
    return await _load(incident_id, caller)


@router.post("/{incident_id}/feedback", response_model=list[FeedbackItem])
async def give_feedback(
    incident_id: uuid.UUID, request: FeedbackRequest, caller: Caller = Depends(get_caller)
) -> list[FeedbackItem]:
    """Thumbs up/down on the analysis, one root cause or one remediation step.
    One vote per part: a new vote replaces the old one; "clear" removes it."""
    index = -1 if request.target == "overall" else request.index
    if request.target != "overall" and index < 0:
        raise HTTPException(status_code=422, detail="index is required for root_cause and remediation feedback")
    async with get_session() as session:
        incident = await session.get(Incident, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        if not _can_give_feedback(incident, caller):
            raise HTTPException(status_code=403, detail="Only the person who submitted this incident can rate it")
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
