import sys
import types

from rootcause.rag.retriever import (
    MIN_RERANK_SCORE,
    HybridRetriever,
    RetrievalResult,
    _rrf,
    _tokenize,
)


def test_tokenize_lowercases():
    assert _tokenize("Hello World") == ["hello", "world"]


def test_tokenize_splits_on_space():
    assert _tokenize("a b c") == ["a", "b", "c"]


def test_rrf_single_ranking():
    ranking = [0, 1, 2]
    result = _rrf([ranking])
    indices = [idx for idx, _ in result]
    assert indices[0] == 0  # highest ranked doc should have highest score


def test_rrf_fuses_two_rankings():
    # Both rankings agree on doc 0 being first
    r1 = [0, 1, 2]
    r2 = [0, 2, 1]
    result = _rrf([r1, r2])
    assert result[0][0] == 0  # doc 0 should still win


def test_rrf_scores_are_positive():
    result = _rrf([[0, 1, 2], [1, 0, 2]])
    for _, score in result:
        assert score > 0


def test_retriever_falls_back_to_bm25_without_qdrant(monkeypatch):
    retriever = HybridRetriever()
    # Patch load_corpus to return minimal docs
    from rootcause.rag.loader import Document
    fake_docs = [
        Document(doc_id="RB-001", title="Postgres runbook", content="postgres connection pool", source="runbook"),
        Document(doc_id="RB-002", title="Redis runbook", content="redis memory eviction", source="runbook"),
    ]
    monkeypatch.setattr("rootcause.rag.retriever.load_corpus", lambda: fake_docs)
    monkeypatch.setattr("rootcause.core.config.get_settings", lambda: type("S", (), {"qdrant_url": "", "cohere_api_key": ""})())

    results = retriever.retrieve("postgres connection issues", top_k=2)
    assert len(results) > 0
    assert isinstance(results[0], RetrievalResult)
    assert results[0].doc_id in ("RB-001", "RB-002")


def _fake_cohere_module(relevance_scores: list[float]):
    """Build a fake `cohere` module whose Client().rerank() returns the given
    per-document relevance scores, in document order."""
    hit_cls = types.SimpleNamespace
    response = types.SimpleNamespace(
        results=[hit_cls(index=i, relevance_score=s) for i, s in enumerate(relevance_scores)]
    )

    class FakeClient:
        def __init__(self, api_key):
            pass

        def rerank(self, model, query, documents, top_n):
            return response

    fake_module = types.ModuleType("cohere")
    fake_module.Client = FakeClient
    return fake_module


def test_rerank_drops_results_below_min_score(monkeypatch):
    monkeypatch.setitem(sys.modules, "cohere", _fake_cohere_module([0.9, 0.01, 0.5]))
    retriever = HybridRetriever()
    results = [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=0.0, metadata={})
        for i in range(3)
    ]
    reranked = retriever.rerank("query", results, cohere_api_key="fake-key", top_k=3)
    assert all(r.score >= MIN_RERANK_SCORE for r in reranked)
    assert [r.doc_id for r in reranked] == ["D0", "D2"]


def _retriever_with_fake_vectors(monkeypatch, qdrant_client):
    """A retriever over 3 tiny docs whose vector leg uses ``qdrant_client``."""
    from rootcause.rag.loader import Document

    docs = [
        Document(doc_id="RB-001", title="Postgres", content="postgres connection pool exhausted", source="runbook"),
        Document(doc_id="RB-002", title="Redis", content="redis memory eviction", source="runbook"),
        Document(doc_id="RB-003", title="DNS", content="dns resolution failures", source="runbook"),
    ]
    monkeypatch.setattr("rootcause.rag.retriever.load_corpus", lambda: docs)
    monkeypatch.setattr(
        "rootcause.core.config.get_settings",
        lambda: types.SimpleNamespace(qdrant_url="", cohere_api_key=""),
    )
    monkeypatch.setattr("rootcause.rag.retriever._cohere_embed", lambda texts, api_key, input_type="": [[0.1, 0.2]])
    retriever = HybridRetriever()
    retriever._init()
    retriever._use_vectors = True
    retriever._cohere_api_key = "fake-key"
    retriever._qdrant_sync = qdrant_client
    return retriever


class _FakeQdrant:
    """Mimics qdrant-client >= 1.16: query_points() exists, search() does not."""

    def __init__(self, ids):
        self._ids = ids
        self.calls = []

    def query_points(self, collection_name, query, limit, with_payload):
        self.calls.append({"collection_name": collection_name, "query": query, "limit": limit})
        return types.SimpleNamespace(points=[types.SimpleNamespace(id=i, score=1.0) for i in self._ids])


def test_retrieve_fuses_vector_hits_via_query_points(monkeypatch):
    fake = _FakeQdrant(ids=[2])  # vectors say RB-003, which BM25 ranks last
    retriever = _retriever_with_fake_vectors(monkeypatch, fake)

    results = retriever.retrieve("postgres connection", top_k=3)

    assert len(fake.calls) == 1
    assert fake.calls[0]["query"] == [0.1, 0.2]
    assert retriever.vector_failures == 0
    # BM25 alone ranks RB-001, RB-002, RB-003. RRF adds the vector ranking,
    # which lifts RB-003 from last to first: proof the vector leg is fused.
    assert [r.doc_id for r in results] == ["RB-003", "RB-001", "RB-002"]


def test_vector_failure_is_logged_at_error_and_counted(monkeypatch, caplog):
    # A client with no query_points, like the removed search() call: every
    # query used to fail silently at DEBUG level.
    retriever = _retriever_with_fake_vectors(monkeypatch, object())

    with caplog.at_level("DEBUG", logger="rootcause.rag.retriever"):
        results = retriever.retrieve("postgres connection", top_k=2)

    assert results and results[0].doc_id == "RB-001"  # still serves BM25 results
    assert retriever.vector_failures == 1
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert errors and "BM25-only" in errors[0].getMessage()


def test_failed_query_embedding_is_logged_at_error(monkeypatch, caplog):
    retriever = _retriever_with_fake_vectors(monkeypatch, _FakeQdrant(ids=[0]))
    monkeypatch.setattr("rootcause.rag.retriever._cohere_embed", lambda texts, api_key, input_type="": None)

    with caplog.at_level("DEBUG", logger="rootcause.rag.retriever"):
        retriever.retrieve("postgres", top_k=2)

    assert retriever.vector_failures == 1
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_missing_vector_config_is_a_warning_not_info(monkeypatch, caplog):
    from rootcause.rag.loader import Document

    monkeypatch.setattr(
        "rootcause.rag.retriever.load_corpus",
        lambda: [Document(doc_id="RB-001", title="t", content="c", source="runbook")],
    )
    monkeypatch.setattr(
        "rootcause.core.config.get_settings",
        lambda: types.SimpleNamespace(qdrant_url="", cohere_api_key=""),
    )
    with caplog.at_level("DEBUG", logger="rootcause.rag.retriever"):
        HybridRetriever()._init()
    assert any(r.levelname == "WARNING" and "BM25-only" in r.getMessage() for r in caplog.records)


def test_rerank_failure_is_logged_at_error_and_counted(monkeypatch, caplog):
    class FailingClient:
        def __init__(self, api_key):
            pass

        def rerank(self, **kwargs):
            raise RuntimeError("429 too many requests")

    fake_module = types.ModuleType("cohere")
    fake_module.Client = FailingClient
    monkeypatch.setitem(sys.modules, "cohere", fake_module)
    retriever = HybridRetriever()
    results = [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=0.0, metadata={})
        for i in range(3)
    ]
    with caplog.at_level("DEBUG", logger="rootcause.rag.retriever"):
        out = retriever.rerank("q", results, cohere_api_key="fake-key", top_k=2)

    assert [r.doc_id for r in out] == ["D0", "D1"]  # still serves the fused order
    assert retriever.rerank_failures == 1
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_rerank_returns_empty_when_all_below_min_score(monkeypatch):
    monkeypatch.setitem(sys.modules, "cohere", _fake_cohere_module([0.01, 0.02]))
    retriever = HybridRetriever()
    results = [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=0.0, metadata={})
        for i in range(2)
    ]
    reranked = retriever.rerank("query", results, cohere_api_key="fake-key", top_k=2)
    assert reranked == []
