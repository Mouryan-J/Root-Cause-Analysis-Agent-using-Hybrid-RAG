"""
Job queue, worker and API against a real PostgreSQL.

Set TEST_DATABASE_URL (postgresql+asyncpg://...) to run them; CI starts a
postgres service and sets it. The tables are truncated before each test, so
point it at a database used only for tests. Only the LLM pipeline is stubbed:
the HTTP layer, the queue SQL (FOR UPDATE SKIP LOCKED, leases, fencing), the
worker and the database are all real.
"""
import asyncio
import os
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text

from rootcause.core.config import get_settings

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set: real-Postgres tests skipped"
)

INCIDENT = {
    "title": "Checkout requests failing with 500s",
    "description": "checkout-service returns HTTP 500 for 40% of requests since 14:02 UTC.",
    "service": "checkout-service",
    "severity": "high",
    "logs": "14:02:12 FATAL: remaining connection slots are reserved\n14:02:13 INFO retrying",
    "metrics": {"db_connections": 197, "db_max_connections": 200},
    "labels": {"team": "payments"},
}

FINAL = {
    "root_causes": [
        {
            "description": "Postgres connection exhaustion",
            "confidence": 0.9,
            "evidence": ["FATAL: remaining connection slots are reserved", "db_connections: 197"],
        }
    ],
    "contributing_factors": ["150 idle-in-transaction connections"],
    "remediation_steps": ["Terminate idle connections older than 10 minutes"],
    "summary": "The pool ran out of connections.",
    "runbooks_referenced": ["RB-001"],
    "model_used": "claude-haiku-5-5",
    "retrieved_docs": [
        {"doc_id": "RB-001", "title": "PostgreSQL High Connection Count", "source": "runbook", "score": 0.91,
         "reranked": True, "excerpt": "..."}
    ],
}
STEPS = ("triage", "retrieval", "rca", "remediation")


async def _succeeding_pipeline(incident_id, on_step=None, **fields):
    state = {**fields, **FINAL, "completed_steps": []}
    for step in STEPS:
        await on_step(step, "running", state)
        state["completed_steps"].append(step)
        await on_step(step, "done", state)
    return state


async def _failing_pipeline(incident_id, on_step=None, **fields):
    await on_step("triage", "running", {})
    raise RuntimeError("LLM pipeline exploded")


@pytest.fixture()
async def db(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    get_settings.cache_clear()
    from rootcause.db import postgres

    await postgres.init_postgres()
    async with postgres._engine.begin() as conn:
        await conn.execute(text("TRUNCATE incidents, analysis_jobs, feedback CASCADE"))
    yield postgres
    await postgres.close_postgres()


@pytest.fixture()
async def api(db):
    from rootcause.api.app import create_app

    transport = httpx.ASGITransport(app=create_app())  # no lifespan: the db fixture set Postgres up
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _submit(api) -> str:
    resp = await api.post("/incidents/analyze", json={**INCIDENT, "started_at": datetime.now(UTC).isoformat()})
    assert resp.status_code == 202, resp.text
    return resp.json()["incident_id"]


async def _sql(db, statement: str, **params):
    async with db._engine.begin() as conn:
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None


async def test_submit_stores_incident_and_queued_job(api):
    incident_id = await _submit(api)

    result = (await api.get(f"/incidents/{incident_id}")).json()

    assert result["status"] == "queued"
    assert result["job"] == {"status": "queued", "attempts": 0, "max_attempts": 3, "last_error": None}
    assert [p["status"] for p in result["progress"]] == ["pending"] * 4
    assert result["logs"] == INCIDENT["logs"] and result["title"] == INCIDENT["title"]


async def test_worker_runs_a_job_end_to_end(api, monkeypatch):
    from rootcause.jobs import queue, worker

    monkeypatch.setattr(worker, "run_analysis", _succeeding_pipeline)
    incident_id = await _submit(api)

    job = await queue.claim_next("w1")
    assert job is not None and str(job.incident_id) == incident_id and job.attempts == 1
    assert await worker.process(job, "w1") == "done"

    result = (await api.get(f"/incidents/{incident_id}")).json()
    assert result["status"] == "complete" and result["completed_at"]
    assert result["job"]["status"] == "done" and result["job"]["attempts"] == 1
    assert [p["status"] for p in result["progress"]] == ["done"] * 4
    assert all(p["started_at"] and p["finished_at"] for p in result["progress"])
    rc = result["root_causes"][0]
    # Evidence links back to its source: log line 1 and the db_connections metric.
    assert rc["evidence_refs"] == [
        {"kind": "log", "line": 1, "key": None, "doc_id": None},
        {"kind": "metric", "line": None, "key": "db_connections", "doc_id": None},
    ]
    assert result["retrieved_docs"][0]["doc_id"] == "RB-001"
    history = (await api.get("/incidents/?limit=100")).json()
    assert [i["status"] for i in history if i["incident_id"] == incident_id] == ["complete"]


async def test_failed_attempts_retry_with_backoff_then_fail(api, db, monkeypatch):
    from rootcause.jobs import queue, worker

    monkeypatch.setattr(worker, "run_analysis", _failing_pipeline)
    incident_id = await _submit(api)

    job = await queue.claim_next("w1")
    assert await worker.process(job, "w1") == "queued"
    result = (await api.get(f"/incidents/{incident_id}")).json()
    assert result["status"] == "queued"
    assert result["job"]["attempts"] == 1 and "LLM pipeline exploded" in result["job"]["last_error"]
    assert result["progress"][0]["status"] == "failed"
    assert await queue.claim_next("w1") is None  # backing off

    for attempt in (2, 3):
        await _sql(db, "UPDATE analysis_jobs SET run_after = now()")
        job = await queue.claim_next("w1")
        assert job.attempts == attempt
        outcome = await worker.process(job, "w1")
    assert outcome == "failed"
    result = (await api.get(f"/incidents/{incident_id}")).json()
    assert result["status"] == "failed" and result["job"]["status"] == "failed"
    await _sql(db, "UPDATE analysis_jobs SET run_after = now()")
    assert await queue.claim_next("w1") is None  # gave up for good


async def test_expired_lease_is_taken_over_and_old_owner_is_fenced(api, db):
    from rootcause.db.postgres import get_session
    from rootcause.jobs import queue

    await _submit(api)
    first = await queue.claim_next("worker-a")
    assert await queue.claim_next("worker-b") is None  # leased to worker-a

    await _sql(db, "UPDATE analysis_jobs SET locked_until = now() - interval '1 second'")  # worker-a "died"
    second = await queue.claim_next("worker-b")

    assert second is not None and second.id == first.id and second.attempts == 2
    assert await queue.heartbeat(first.id, "worker-a") is False
    async with get_session() as session:
        assert await queue.complete_in(session, first.id, "worker-a", []) is False
    assert await queue.heartbeat(second.id, "worker-b") is True


async def test_concurrent_claims_never_take_the_same_job(api):
    from rootcause.jobs import queue

    await _submit(api)
    await _submit(api)

    a, b, c = await asyncio.gather(queue.claim_next("a"), queue.claim_next("b"), queue.claim_next("c"))

    claimed = [j.id for j in (a, b, c) if j is not None]
    assert len(claimed) == 2 and len(set(claimed)) == 2


async def test_shutdown_gives_the_running_job_back(api, monkeypatch):
    from rootcause.jobs import queue, worker

    started = asyncio.Event()

    async def slow_pipeline(incident_id, on_step=None, **fields):
        await on_step("triage", "running", {})
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(worker, "run_analysis", slow_pipeline)
    incident_id = await _submit(api)
    stop = asyncio.Event()
    runner = asyncio.create_task(worker.run(stop, poll_seconds=0.05))
    await asyncio.wait_for(started.wait(), 10)

    stop.set()
    await asyncio.wait_for(runner, 10)

    result = (await api.get(f"/incidents/{incident_id}")).json()
    assert result["job"]["status"] == "queued" and result["job"]["attempts"] == 0  # not counted
    assert await queue.claim_next("next-worker") is not None  # ready for the next worker


async def test_feedback_is_one_vote_per_part_and_can_be_cleared(api):
    incident_id = await _submit(api)
    url = f"/incidents/{incident_id}/feedback"

    await api.post(url, json={"target": "overall", "rating": "up"})
    await api.post(url, json={"target": "overall", "rating": "down", "comment": "wrong service"})
    items = (await api.post(url, json={"target": "root_cause", "index": 0, "rating": "up"})).json()
    assert sorted((i["target"], i["index"], i["rating"]) for i in items) == [
        ("overall", -1, "down"), ("root_cause", 0, "up")
    ]

    items = (await api.post(url, json={"target": "overall", "rating": "clear"})).json()
    assert [(i["target"], i["rating"]) for i in items] == [("root_cause", "up")]
    assert (await api.get(f"/incidents/{incident_id}")).json()["feedback"] == items

    assert (await api.post(url, json={"target": "remediation", "rating": "up"})).status_code == 422
    missing = await api.post(f"/incidents/{uuid.uuid4()}/feedback", json={"target": "overall", "rating": "up"})
    assert missing.status_code == 404


async def test_schema_setup_is_idempotent(db):
    await db.init_postgres()  # a second start (or the API and worker together) must not fail
    rows = await _sql(
        db, "SELECT column_name FROM information_schema.columns WHERE table_name = 'incidents' "
        "AND column_name = 'retrieved_docs'"
    )
    assert rows


async def test_unknown_incident_is_404(api):
    assert (await api.get(f"/incidents/{uuid.uuid4()}")).status_code == 404


def _reset_vector_index(name: str):
    import psycopg

    from rootcause.rag.vector_store import psycopg_dsn

    with psycopg.connect(psycopg_dsn(TEST_DATABASE_URL), autocommit=True) as conn:
        conn.execute(f"DROP TABLE IF EXISTS rag_vectors_{name}")
        conn.execute("CREATE TABLE IF NOT EXISTS rag_index_meta (name text PRIMARY KEY, fingerprint text NOT NULL,"
                     " dim int NOT NULL, n_units int NOT NULL, built_at timestamptz NOT NULL DEFAULT now())")
        conn.execute("DELETE FROM rag_index_meta WHERE name = %s", (name,))


def test_pgvector_index_is_built_once_reused_and_rebuilt_on_change():
    from rootcause.rag.vector_store import PgVectorStore

    _reset_vector_index("test_units")
    store = PgVectorStore(TEST_DATABASE_URL, name="test_units")
    calls = []

    def embed(texts):
        calls.append(len(texts))
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]][: len(texts)]

    assert store.ensure_index(["A", "B", "C"], ["a", "b", "c"], embed, "fake:1")
    assert store.ensure_index(["A", "B", "C"], ["a", "b", "c"], embed, "fake:1")  # reused, not re-embedded
    assert calls == [3]
    assert store.query([0.1, 0.9, 0.0], 2) == [1, 0]  # nearest first, by cosine distance

    assert store.ensure_index(["A", "B", "C"], ["a", "b", "changed"], embed, "fake:1")  # corpus changed
    assert calls == [3, 3]
    assert store.ensure_index(["A", "B", "C"], ["a", "b", "changed"], lambda t: None, "fake:2") is False


def test_retriever_uses_pgvector_for_its_vector_leg(monkeypatch):
    import hashlib
    import types

    from rootcause.rag import retriever as retriever_module
    from rootcause.rag.loader import Document

    def fake_embed(texts, api_key, input_type="search_document"):
        # Deterministic 8-dim "embedding" from word hashes: similar words, similar vectors.
        out = []
        for t in texts:
            v = [0.0] * 8
            for w in t.lower().split():
                v[hashlib.sha256(w.encode()).digest()[0] % 8] += 1.0
            out.append(v)
        return out

    docs = [
        Document(doc_id="RB-001", title="t", content="postgres connection pool exhausted", source="runbook"),
        Document(doc_id="RB-002", title="t", content="redis memory eviction storm", source="runbook"),
        Document(doc_id="RB-003", title="t", content="dns resolution failures upstream", source="runbook"),
    ]
    monkeypatch.setattr(retriever_module, "load_corpus", lambda: docs)
    monkeypatch.setattr(retriever_module, "_cohere_embed", fake_embed)
    monkeypatch.setattr(
        "rootcause.core.config.get_settings",
        lambda: types.SimpleNamespace(cohere_api_key="fake", qdrant_url="", database_url=TEST_DATABASE_URL),
    )
    _reset_vector_index("document")
    retriever = retriever_module.HybridRetriever()
    assert retriever.vector_store == "pgvector"

    results = retriever.retrieve("redis memory eviction", top_k=3)

    assert retriever._use_vectors and retriever._pgvector is not None
    assert retriever.vector_failures == 0
    assert results[0].doc_id == "RB-002"
