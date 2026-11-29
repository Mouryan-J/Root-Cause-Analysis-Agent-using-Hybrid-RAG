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
    retriever.min_rerank_score = 0.05
    results = [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=0.0, metadata={})
        for i in range(3)
    ]
    reranked = retriever.rerank("query", results, cohere_api_key="fake-key", top_k=3)
    assert all(r.score >= 0.05 for r in reranked)
    assert [r.doc_id for r in reranked] == ["D0", "D2"]


def test_default_floor_keeps_every_reranked_doc(monkeypatch):
    # Phase 3 removed the 0.05 floor: it emptied most result lists.
    assert MIN_RERANK_SCORE == 0.0
    monkeypatch.setitem(sys.modules, "cohere", _fake_cohere_module([0.9, 0.01, 0.5]))
    results = [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=0.0, metadata={})
        for i in range(3)
    ]
    reranked = HybridRetriever().rerank("query", results, cohere_api_key="fake-key", top_k=3)
    assert [r.doc_id for r in reranked] == ["D0", "D1", "D2"]
    assert all(r.reranked for r in reranked)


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
    assert not any(r.reranked for r in out)  # and marks it as not reranked
    assert retriever.rerank_failures == 1
    assert any(r.levelname == "ERROR" for r in caplog.records)


def test_rerank_returns_empty_when_all_below_min_score(monkeypatch):
    monkeypatch.setitem(sys.modules, "cohere", _fake_cohere_module([0.01, 0.02]))
    retriever = HybridRetriever()
    retriever.min_rerank_score = 0.05
    results = [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=0.0, metadata={})
        for i in range(2)
    ]
    reranked = retriever.rerank("query", results, cohere_api_key="fake-key", top_k=2)
    assert reranked == []


def _capturing_cohere_module(sent: list):
    """A fake `cohere` whose rerank() records the documents it was sent and
    scores them 0.9, 0.01, 0.5, ... in document order."""
    class CapturingClient:
        def __init__(self, api_key):
            pass

        def rerank(self, model, query, documents, top_n):
            sent.extend(documents)
            scores = [0.9, 0.01, 0.5][: len(documents)]
            return types.SimpleNamespace(
                results=[types.SimpleNamespace(index=i, relevance_score=s) for i, s in enumerate(scores)]
            )

    fake_module = types.ModuleType("cohere")
    fake_module.Client = CapturingClient
    return fake_module


def _long_results(n: int) -> list[RetrievalResult]:
    return [
        RetrievalResult(doc_id=f"D{i}", title="t", content=f"D{i} " + "x" * 2000, source="runbook", score=0.0, metadata={})
        for i in range(n)
    ]


def test_rerank_truncates_when_doc_chars_is_set(monkeypatch):
    sent: list[str] = []
    monkeypatch.setitem(sys.modules, "cohere", _capturing_cohere_module(sent))
    retriever = HybridRetriever()
    retriever.rerank_doc_chars = 512
    retriever.rerank("q", _long_results(2), cohere_api_key="fake-key", top_k=2)
    assert [len(d) for d in sent] == [512, 512]


def test_rerank_sends_whole_document_by_default(monkeypatch):
    sent: list[str] = []
    monkeypatch.setitem(sys.modules, "cohere", _capturing_cohere_module(sent))
    results = _long_results(2)
    HybridRetriever().rerank("q", results, cohere_api_key="fake-key", top_k=2)
    assert sent == [r.content for r in results]


def test_rerank_min_score_override_keeps_low_scores(monkeypatch):
    monkeypatch.setitem(sys.modules, "cohere", _capturing_cohere_module([]))
    out = HybridRetriever().rerank("q", _long_results(3), cohere_api_key="fake-key", top_k=3, min_score=0.0)
    assert [r.doc_id for r in out] == ["D0", "D1", "D2"]
    assert [r.score for r in out] == [0.9, 0.01, 0.5]


def test_rerank_uses_instance_floor(monkeypatch):
    monkeypatch.setitem(sys.modules, "cohere", _capturing_cohere_module([]))
    retriever = HybridRetriever()
    retriever.min_rerank_score = 0.6
    out = retriever.rerank("q", _long_results(3), cohere_api_key="fake-key", top_k=3)
    assert [r.doc_id for r in out] == ["D0"]


def test_words_tokenizer_strips_punctuation_and_splits_identifiers():
    from rootcause.rag.retriever import _tokenize_words

    assert _tokenize_words("FATAL: max_connections reached,") == ["fatal", "max", "connections", "reached"]
    assert _tokenize_words("OOMKilled pod") == ["oom", "killed", "pod"]
    assert _tokenize_words("pg_stat_activity /var/log/pods HTTP 503") == [
        "pg", "stat", "activity", "var", "log", "pods", "http", "503",
    ]


def test_tokenizer_setting_is_used_for_index_and_query(monkeypatch):
    from rootcause.rag.loader import Document

    docs = [
        Document(doc_id="RB-001", title="t", content="max_connections exhausted", source="runbook"),
        Document(doc_id="RB-002", title="t", content="dns lookup failed", source="runbook"),
        Document(doc_id="RB-003", title="t", content="disk full on node", source="runbook"),
    ]
    monkeypatch.setattr("rootcause.rag.retriever.load_corpus", lambda: docs)
    monkeypatch.setattr(
        "rootcause.core.config.get_settings", lambda: types.SimpleNamespace(qdrant_url="", cohere_api_key="")
    )
    retriever = HybridRetriever()
    retriever.tokenizer = "words"
    # "connections" only matches once the identifier is split.
    assert retriever.retrieve("too many connections", top_k=1)[0].doc_id == "RB-001"


def test_split_sections_header_then_one_unit_per_h2_section():
    from rootcause.rag.chunking import split_sections
    from rootcause.rag.loader import Document

    content = (
        "# RB-009 Disk pressure\n\n**Tags:** disk\n\n## Symptoms\n- DiskPressure\n\n"
        "## Diagnostic Steps\n```bash\n## not a heading inside code\ndf -h\n```\n\n## Remediation Steps\n- prune images\n"
    )
    units = split_sections(Document(doc_id="RB-009", title="RB-009 Disk pressure", content=content, source="runbook"))
    assert units[0] == "# RB-009 Disk pressure\n\n**Tags:** disk"
    assert [u.splitlines()[1] for u in units[1:]] == ["## Symptoms", "## Diagnostic Steps", "## Remediation Steps"]
    assert all(u.startswith("# RB-009 Disk pressure\n") for u in units[1:])
    assert "## not a heading inside code" in units[2]


def test_section_index_ranks_a_document_by_its_best_section(monkeypatch):
    from rootcause.rag.loader import Document

    long_noise = "\n".join(f"- unrelated line {i} about queues" for i in range(60))
    docs = [
        Document(doc_id="RB-001", title="Queues", content=f"# Queues\n## Symptoms\n{long_noise}\n## Fix\n- inode exhaustion df -i", source="runbook"),
        Document(doc_id="RB-002", title="Disk", content="# Disk\n## Symptoms\n- disk full\n", source="runbook"),
    ]
    monkeypatch.setattr("rootcause.rag.retriever.load_corpus", lambda: docs)
    monkeypatch.setattr(
        "rootcause.core.config.get_settings", lambda: types.SimpleNamespace(qdrant_url="", cohere_api_key="")
    )
    retriever = HybridRetriever()
    retriever.index_unit = "section"
    results = retriever.retrieve("inode exhaustion", top_k=2)
    assert len(retriever._units) == 5  # (header + 2 sections) + (header + 1 section)
    assert [r.doc_id for r in results] == ["RB-001", "RB-002"]
    assert results[0].content == docs[0].content  # results are still whole documents


def _mixed_corpus(monkeypatch, n_runbooks: int, n_postmortems: int):
    from rootcause.rag.loader import Document

    docs = [Document(doc_id=f"RB-{i:03d}", title="t", content=f"runbook {i} disk", source="runbook")
            for i in range(n_runbooks)]
    docs += [Document(doc_id=f"PM-{i:03d}", title="t", content=f"postmortem {i} disk disk", source="postmortem")
             for i in range(n_postmortems)]
    monkeypatch.setattr("rootcause.rag.retriever.load_corpus", lambda: docs)
    monkeypatch.setattr(
        "rootcause.core.config.get_settings", lambda: types.SimpleNamespace(qdrant_url="", cohere_api_key="")
    )
    return docs


def _uniform_cohere(sent: list):
    """Fake cohere: rerank keeps the given order, scores 1.0, 0.9, ... and records the documents."""
    class Client:
        def __init__(self, api_key):
            pass

        def rerank(self, model, query, documents, top_n):
            sent.append(list(documents))
            hits = [types.SimpleNamespace(index=i, relevance_score=1.0 - i / 100) for i in range(len(documents))]
            return types.SimpleNamespace(results=hits[:top_n])

    module = types.ModuleType("cohere")
    module.Client = Client
    return module


def test_search_reranks_candidate_pool_and_delivers_top_k(monkeypatch):
    _mixed_corpus(monkeypatch, 10, 10)
    sent: list = []
    monkeypatch.setitem(sys.modules, "cohere", _uniform_cohere(sent))
    retriever = HybridRetriever()
    out = retriever.search("disk", cohere_api_key="fake-key", top_k=6)
    assert len(sent[0]) == 12 and len(out) == 6  # production: rerank 12, deliver 6

    retriever.candidate_pool = 15
    retriever.search("disk", cohere_api_key="fake-key", top_k=6)
    assert len(sent[1]) == 15


def test_search_runbook_quota_fills_pool_and_delivers_runbooks_first(monkeypatch):
    _mixed_corpus(monkeypatch, 10, 10)
    sent: list = []
    monkeypatch.setitem(sys.modules, "cohere", _uniform_cohere(sent))
    retriever = HybridRetriever()
    retriever.runbook_quota = (8, 4)
    out = retriever.search("disk", cohere_api_key="fake-key", top_k=6)
    assert len(sent[0]) == 12  # 8 runbooks + 4 postmortems
    assert sum(d.startswith("runbook") for d in sent[0]) == 8
    assert [r.source for r in out] == ["runbook"] * 4 + ["postmortem"] * 2


def _scored(scores: list[float], reranked: bool = True) -> list[RetrievalResult]:
    return [
        RetrievalResult(doc_id=f"D{i}", title="t", content="c", source="runbook", score=s, metadata={}, reranked=reranked)
        for i, s in enumerate(scores)
    ]


def test_adaptive_cut_keeps_docs_near_a_confident_top_score():
    from rootcause.rag.retriever import adaptive_cut

    # Top 0.8 is confident: keep docs scoring >= 0.25 * 0.8 = 0.2, in the given order.
    assert [r.doc_id for r in adaptive_cut(_scored([0.8, 0.5, 0.19, 0.3]))] == ["D0", "D1", "D3"]


def test_adaptive_cut_falls_back_to_top_three_when_unsure():
    from rootcause.rag.retriever import adaptive_cut

    assert [r.doc_id for r in adaptive_cut(_scored([0.05, 0.04, 0.01, 0.001, 0.0]))] == ["D0", "D1", "D2"]
    assert adaptive_cut([]) == []


def test_cut_is_adaptive_by_default_and_skips_unreranked_lists():
    retriever = HybridRetriever()
    docs = _scored([0.8, 0.01, 0.01])
    assert retriever.cutoff == "adaptive"  # Phase 3 experiment 7, adopted
    assert [r.doc_id for r in retriever.cut(docs)] == ["D0"]
    retriever.cutoff = "fixed"
    assert retriever.cut(docs) == docs
    retriever.cutoff = "adaptive"
    fused_fallback = _scored([0.03, 0.02, 0.01], reranked=False)
    assert retriever.cut(fused_fallback) == fused_fallback  # a failed rerank is never cut
