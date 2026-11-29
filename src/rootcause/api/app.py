import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from rootcause.api.routes import documents, graph, health, incidents, samples
from rootcause.core.config import get_settings
from rootcause.core.logging import configure_logging, get_logger
from rootcause.core.security import origin_check_failed, validate_security_settings
from rootcause.core.telemetry import init_otel
from rootcause.db import (
    close_neo4j,
    close_postgres,
    init_neo4j,
    init_postgres,
)

logger = get_logger(__name__)

# The API serves requests and stores incidents; the analysis itself runs in the
# worker (python -m rootcause.worker), which needs the graph and the vectors.
_OPTIONAL_DBS = [
    ("Neo4j", init_neo4j, close_neo4j),
]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = get_settings()
    logger.info("rootcause_starting", env=settings.app_env)

    init_otel(settings.app_env)

    # PostgreSQL is required — raise if unavailable
    await init_postgres()

    # Optional databases — warn and continue if unavailable
    for name, init_fn, _ in _OPTIONAL_DBS:
        try:
            await init_fn()
        except Exception as exc:
            logger.warning(f"{name.lower()}_unavailable", error=str(exc))

    yield

    logger.info("rootcause_shutdown")
    await close_postgres()
    for _name, _, close_fn in _OPTIONAL_DBS:
        try:
            await close_fn()
        except Exception:
            pass


def create_app() -> FastAPI:
    settings = get_settings()
    validate_security_settings(settings)

    app = FastAPI(
        title="RootCause",
        description="Autonomous Incident RCA and Response Copilot",
        version="0.1.0",
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url="/redoc" if settings.app_env != "production" else None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def origin_verify_middleware(request: Request, call_next) -> Response:
        # Behind CloudFront: refuse anything that did not come through it.
        if origin_check_failed(request, get_settings()):
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})
        return await call_next(request)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next) -> Response:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        response: Response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @app.middleware("http")
    async def logging_middleware(request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        logger.info(
            "http_request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
        )
        return response

    # Only the configured frontend origin(s) may call the API from a browser.
    # Added last, so it wraps everything and answers preflight requests first.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "X-Visitor-Id"],
        expose_headers=["X-Request-ID"],
        allow_credentials=False,
    )

    app.include_router(health.router)
    app.include_router(incidents.router)
    app.include_router(graph.router)
    app.include_router(documents.router)
    app.include_router(samples.router)

    return app
