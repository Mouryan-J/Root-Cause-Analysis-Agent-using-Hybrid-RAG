"""Phase 4 pieces that need no database: log excerpts, evidence links, progress."""
import uuid

from rootcause.agents.logs import LOG_EXCERPT_CHARS, log_excerpt
from rootcause.agents.rca import locate_evidence
from rootcause.jobs.worker import results_for, set_step


def test_short_logs_are_returned_unchanged():
    logs = "line 1\nERROR something\nline 3"
    assert log_excerpt(logs) == logs
    assert log_excerpt(None) == "" and log_excerpt("") == ""


def test_long_logs_keep_head_tail_and_problem_lines_in_order():
    lines = [f"INFO request {i} ok" for i in range(2000)]
    lines[700] = "ERROR db: connection refused (pool exhausted)"
    lines[1500] = "WARN gc pause 900ms"
    logs = "\n".join(lines)

    excerpt = log_excerpt(logs)

    assert len(excerpt) <= LOG_EXCERPT_CHARS
    assert excerpt.startswith("INFO request 0 ok")
    assert excerpt.rstrip().endswith("INFO request 1999 ok")
    assert "ERROR db: connection refused" in excerpt and "WARN gc pause 900ms" in excerpt
    assert excerpt.index("connection refused") < excerpt.index("gc pause")  # original order
    assert "lines omitted" in excerpt


def test_locate_evidence_points_at_its_source():
    state = {
        "title": "Checkout failing",
        "description": "payment-service returns 503",
        "service": "payment-service",
        "logs": "12:00:01 INFO start\n12:00:02 ERROR redis: OOM command not allowed",
        "metrics": {"redis_used_memory": "8GB"},
        "service_graph": {"depends_on": [{"name": "redis", "dep_type": "cache"}], "depended_on_by": []},
    }
    docs = [{"doc_id": "RB-003", "excerpt": "Redis maxmemory reached: set an eviction policy"}]

    assert locate_evidence("ERROR redis: OOM command not allowed", state, docs) == {"kind": "log", "line": 2}
    assert locate_evidence("redis_used_memory: 8GB", state, docs) == {"kind": "metric", "key": "redis_used_memory"}
    assert locate_evidence("payment-service returns 503", state, docs) == {"kind": "description"}
    assert locate_evidence("payment-service depends on redis (cache)", state, docs) == {"kind": "graph"}
    assert locate_evidence("set an eviction policy", state, docs) == {"kind": "document", "doc_id": "RB-003"}
    assert locate_evidence("the moon is made of cheese", state, docs) is None
    assert locate_evidence("--", state, docs) is None


def test_results_for_adds_aligned_evidence_refs_and_doc_list():
    final = {
        "logs": "ERROR disk full on /var/lib/postgresql",
        "root_causes": [{"description": "d", "confidence": 0.8, "evidence": ["ERROR disk full", "invented"]}],
        "retrieved_docs": [{"doc_id": "RB-009", "title": "Disk", "source": "runbook", "score": 0.5,
                            "reranked": True, "excerpt": "long text"}],
        "model_used": "claude-haiku-5-5",
    }
    out = results_for(final)
    assert out["root_causes"][0]["evidence_refs"] == [{"kind": "log", "line": 1}, None]
    assert out["retrieved_docs"] == [
        {"doc_id": "RB-009", "title": "Disk", "source": "runbook", "score": 0.5, "reranked": True}
    ]  # no excerpt stored


def test_set_step_records_status_times_and_detail():
    progress = [{"step": "triage", "status": "pending"}, {"step": "rca", "status": "pending"}]
    set_step(progress, "rca", "running")
    set_step(progress, "rca", "done", "2 hypotheses")
    assert progress[0] == {"step": "triage", "status": "pending"}
    assert progress[1]["status"] == "done" and progress[1]["detail"] == "2 hypotheses"
    assert progress[1]["started_at"] <= progress[1]["finished_at"]


async def test_run_analysis_reports_each_step_starting_then_finishing(monkeypatch):
    """The real LangGraph pipeline, offline: with no API keys every agent uses its
    fallback, and retrieval is BM25 only."""
    from rootcause.agents import graph
    from rootcause.agents import retrieval as retrieval_module

    monkeypatch.setattr(
        retrieval_module, "get_service_dependencies", lambda s: {"depends_on": [], "depended_on_by": []}
    )
    events = []

    async def on_step(step, status, state):
        events.append((step, status))

    final = await graph.run_analysis(
        incident_id=uuid.uuid4(), title="Checkout failing", description="payment-service 503s",
        service="payment-service", severity="high", logs="ERROR redis OOM", on_step=on_step,
    )

    assert events == [(s, st) for s in ("triage", "retrieval", "rca", "remediation") for st in ("running", "done")]
    assert final["completed_steps"] == ["triage", "retrieval", "rca", "remediation"]
    assert graph.step_detail("rca", final).endswith("(fallback)")


def test_psycopg_dsn_drops_the_sqlalchemy_driver():
    from rootcause.rag.vector_store import psycopg_dsn, vector_literal

    assert psycopg_dsn("postgresql+asyncpg://u:p@h:5432/db") == "postgresql://u:p@h:5432/db"
    assert psycopg_dsn("postgresql://u:p@h/db") == "postgresql://u:p@h/db"
    assert vector_literal([1, 0.5]) == "[1.0,0.5]"


def test_get_retriever_applies_the_vector_store_setting(monkeypatch):
    from rootcause.rag import retriever as retriever_module

    monkeypatch.setenv("VECTOR_STORE", "qdrant")
    from rootcause.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr(retriever_module, "_retriever", None)
    assert retriever_module.get_retriever().vector_store == "qdrant"
    monkeypatch.setattr(retriever_module, "_retriever", None)
