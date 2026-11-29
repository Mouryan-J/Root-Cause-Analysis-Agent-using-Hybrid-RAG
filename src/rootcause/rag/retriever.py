"""
Hybrid retriever: BM25 + Qdrant Cloud dense vectors, fused with RRF,
then optional Cohere reranking. Falls back to BM25-only if Qdrant/Cohere
embeddings are unavailable.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from rank_bm25 import BM25Okapi

from rootcause.rag.chunking import split_sections
from rootcause.rag.loader import Document, load_corpus
from rootcause.rag.vector_store import PgVectorStore

log = logging.getLogger(__name__)

# Reranked docs scoring below this are dropped. Phase 2 used 0.05, which
# dropped every doc for 76% of dev queries even when the right runbook ranked
# first; Phase 3 measured dev Recall@1 0.421 at 0.05 and 0.627 at 0.0
# (docs/evaluation-phase3.md). 0.0 keeps the mechanism but filters nothing.
MIN_RERANK_SCORE = 0.0

# How much of each document the reranker sees (None = the whole document).
# Phase 2 sent the first 512 characters, mostly a runbook's title and
# metadata; whole documents raised dev Recall@1 from 0.238 to 0.421.
RERANK_DOC_CHARS: int | None = None


@dataclass
class RetrievalResult:
    doc_id: str
    title: str
    content: str
    source: str
    score: float
    metadata: dict
    # True once Cohere has scored this result. False after a failed or skipped
    # rerank, when ``score`` is still the fused RRF score.
    reranked: bool = False


def _tokenize(text: str) -> list[str]:
    return text.lower().split()


# "maxConnections" -> "max Connections"; "OOMKilled" -> "OOM Killed".
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD = re.compile(r"[a-z0-9]+")


def _tokenize_words(text: str) -> list[str]:
    """Lowercase alphanumeric runs: strips punctuation ("timeout," -> "timeout")
    and splits identifiers (``max_connections``, ``OOMKilled``, ``pg.stat/x``)."""
    return _WORD.findall(_CAMEL_BOUNDARY.sub(" ", text).lower())


TOKENIZERS = {"whitespace": _tokenize, "words": _tokenize_words}
# Phase 3 experiment 3: "words" raised dev Recall@1 from 0.381 to 0.587 for
# BM25 and from 0.627 to 0.643 for the production pipeline.
BM25_TOKENIZER = "words"

# "document" indexes whole documents; "section" indexes each "##" section.
INDEX_UNIT = "document"
SECTIONS_COLLECTION = "rootcause_sections"

# Vector index: the first EMBED_CHARS of each unit, embedded with Cohere.
VECTOR_STORE = "pgvector"
EMBED_CHARS = 2048
EMBEDDING_ID = f"cohere:embed-english-v3.0:search_document:{EMBED_CHARS}"

# How many fused candidates the reranker scores (production: 2 x the 6 docs
# delivered). Vector search returns 2 x this many docs into the fusion.
CANDIDATE_POOL = 12

# Recall stage (Phase 3 experiment 7, adopted): 8 of the 12 candidates and up
# to 4 of the 6 delivered docs are runbooks, best runbooks first. Postmortems
# had pushed the right runbook out of the results for 36 of 45 dev misses.
RUNBOOK_QUOTA: tuple[int, int] | None = (8, 4)
# Precision stage (adopted with it): "adaptive" or "fixed" (always top_k).
CUTOFF = "adaptive"

# Adaptive cut (precision stage). Cohere scores rank well within a query but
# are not calibrated across queries, so the cut is relative to the query's top
# score: if the top doc scores at least ADAPTIVE_CONFIDENT, keep docs scoring
# at least ADAPTIVE_RELATIVE x top; otherwise keep the first ADAPTIVE_FALLBACK.
ADAPTIVE_CONFIDENT = 0.1
ADAPTIVE_RELATIVE = 0.25
ADAPTIVE_FALLBACK = 3


def adaptive_cut(
    results: list[RetrievalResult],
    confident: float = ADAPTIVE_CONFIDENT,
    relative: float = ADAPTIVE_RELATIVE,
    fallback: int = ADAPTIVE_FALLBACK,
) -> list[RetrievalResult]:
    """Keep the docs worth sending to the LLM from a reranked list. Never empty
    when ``results`` is not; keeps the given order (so runbooks-first survives)."""
    if not results:
        return []
    top = max(r.score for r in results)
    if top >= confident:
        return [r for r in results if r.score >= relative * top]
    return results[:fallback]


def _rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking):
            scores[idx] = scores.get(idx, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


def _cohere_embed(texts: list[str], api_key: str, input_type: str = "search_document") -> list[list[float]] | None:
    try:
        import cohere
        co = cohere.Client(api_key=api_key)
        response = co.embed(texts=texts, model="embed-english-v3.0", input_type=input_type)
        return response.embeddings
    except Exception as exc:
        log.warning("cohere_embed_failed: %s", exc)
        return None


def _run_async(coro):
    """Run an async coroutine safely from any thread."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(asyncio.run, coro)
                return future.result()
        return loop.run_until_complete(coro)
    except RuntimeError:
        return asyncio.run(coro)


class HybridRetriever:
    def __init__(self) -> None:
        self._docs: list[Document] = []
        self._bm25: BM25Okapi | None = None
        self._qdrant_collection = "rootcause_runbooks"
        self._use_vectors = False
        self._cohere_api_key: str = ""
        self._initialized = False
        # Counts queries whose vector leg failed and fell back to BM25-only, so
        # evals and monitoring can tell "hybrid" results from silent fallbacks.
        self.vector_failures = 0
        # Same for the Cohere rerank step, which falls back to the fused order.
        self.rerank_failures = 0
        # Tunable per instance so the eval can measure one change at a time.
        self.rerank_doc_chars: int | None = RERANK_DOC_CHARS
        self.min_rerank_score: float = MIN_RERANK_SCORE
        # BM25 tokenizer (a TOKENIZERS key); read when the index is built.
        self.tokenizer: str = BM25_TOKENIZER
        # What BM25 and the vectors index: whole documents, or each "##"
        # section (a document then ranks by its best section). Read at _init.
        self.index_unit: str = INDEX_UNIT
        # (doc index, text) per indexed unit; one per doc in "document" mode.
        self._units: list[tuple[int, str]] = []
        # search(): candidates sent to the reranker, and how deep the vector
        # leg goes into the fusion (None = 2 x CANDIDATE_POOL, i.e. production).
        self.candidate_pool: int = CANDIDATE_POOL
        self.vector_depth: int | None = None
        # search(): None, or (runbooks in the candidate pool, runbooks delivered).
        # Postmortems fill the remaining places; runbooks are delivered first.
        self.runbook_quota: tuple[int, int] | None = RUNBOOK_QUOTA
        # search(): "fixed" delivers top_k docs; "adaptive" applies adaptive_cut().
        self.cutoff: str = CUTOFF
        # Where the vectors live: "pgvector" (the app's Postgres) or "qdrant".
        # get_retriever() applies the VECTOR_STORE setting. Read at _init.
        self.vector_store: str = VECTOR_STORE
        self._pgvector: PgVectorStore | None = None

    def _tokens(self, text: str) -> list[str]:
        return TOKENIZERS[self.tokenizer](text)

    def _build_units(self) -> list[tuple[int, str]]:
        if self.index_unit == "section":
            return [(i, text) for i, d in enumerate(self._docs) for text in split_sections(d)]
        if self.index_unit == "document":
            return [(i, d.content) for i, d in enumerate(self._docs)]
        raise ValueError(f"unknown index_unit {self.index_unit!r}")

    def _doc_ranking(self, unit_ranking: list[int]) -> list[int]:
        """Unit ranking -> document ranking: each doc at the rank of its best unit."""
        seen: set[int] = set()
        docs: list[int] = []
        for unit in unit_ranking:
            if 0 <= unit < len(self._units):
                doc = self._units[unit][0]
                if doc not in seen:
                    seen.add(doc)
                    docs.append(doc)
        return docs

    def _init(self) -> None:
        if self._initialized:
            return
        log.info("Initializing retriever corpus...")
        self._docs = load_corpus()
        self._units = self._build_units()
        if self.index_unit == "section":
            self._qdrant_collection = SECTIONS_COLLECTION
        self._bm25 = BM25Okapi([self._tokens(text) for _, text in self._units])
        log.info("Loaded %d documents (%d %s units) into BM25", len(self._docs), len(self._units), self.index_unit)
        self._try_init_vectors()
        self._initialized = True

    def _try_init_vectors(self) -> None:
        from rootcause.core.config import get_settings

        settings = get_settings()
        missing = "COHERE_API_KEY" if not settings.cohere_api_key else None
        if self.vector_store == "qdrant" and not settings.qdrant_url:
            missing = "QDRANT_URL" if missing is None else f"{missing} and QDRANT_URL"
        if missing:
            log.warning("Vector search disabled: %s is not set. Retrieval is BM25-only.", missing)
            return
        self._cohere_api_key = settings.cohere_api_key
        if self.vector_store == "pgvector":
            self._try_init_pgvector(settings.database_url)
        elif self.vector_store == "qdrant":
            self._try_init_qdrant(settings)
        else:
            raise ValueError(f"unknown vector_store {self.vector_store!r}")

    def _try_init_pgvector(self, database_url: str) -> None:
        try:
            store = PgVectorStore(database_url, name=self.index_unit)
            built = store.ensure_index(
                [self._docs[doc].doc_id for doc, _ in self._units],
                [text[:EMBED_CHARS] for _, text in self._units],
                lambda texts: _cohere_embed(texts, api_key=self._cohere_api_key),
                embedding_id=EMBEDDING_ID,
            )
            if not built:
                log.error("Vector search disabled: Cohere embedding of the corpus failed. Retrieval is BM25-only.")
                return
            self._pgvector = store
            self._use_vectors = True
        except Exception:
            log.exception("Vector search disabled: pgvector setup failed. Retrieval is BM25-only.")
            self._use_vectors = False

    def _try_init_qdrant(self, settings) -> None:
        try:
            from qdrant_client import QdrantClient
            from qdrant_client.models import Distance, PointStruct, VectorParams

            # Use sync client in background thread
            client = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key or None)
            collections = client.get_collections()
            existing = [c.name for c in collections.collections]

            if self._qdrant_collection not in existing:
                log.info("Indexing %d %s units into Qdrant via Cohere embeddings...", len(self._units), self.index_unit)
                embeddings = _cohere_embed(
                    [text[:EMBED_CHARS] for _, text in self._units],
                    api_key=self._cohere_api_key,
                )
                if embeddings is None:
                    log.error("Vector search disabled: Cohere embedding of the corpus failed. Retrieval is BM25-only.")
                    return

                dim = len(embeddings[0])
                client.create_collection(
                    collection_name=self._qdrant_collection,
                    vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
                )
                points = [
                    PointStruct(
                        id=u,
                        vector=embeddings[u],
                        payload={"doc_id": self._docs[doc].doc_id, "title": self._docs[doc].title},
                    )
                    for u, (doc, _) in enumerate(self._units)
                ]
                client.upsert(collection_name=self._qdrant_collection, points=points)
                log.info("Qdrant vector index ready (%d units)", len(self._units))
            else:
                log.info("Qdrant Cloud collection already exists — reusing")

            self._qdrant_sync = client
            self._use_vectors = True

        except Exception:
            log.exception("Vector search disabled: Qdrant setup failed. Retrieval is BM25-only.")
            self._use_vectors = False

    def search(
        self,
        query: str,
        cohere_api_key: str,
        top_k: int = 6,
        min_score: float | None = None,
        cut: bool = True,
    ) -> list[RetrievalResult]:
        """Production retrieval: fused candidates (recall stage), Cohere rerank,
        at most ``top_k`` docs, then the cutoff (precision stage) unless ``cut``
        is False (the eval records the uncut list and applies cut() itself)."""
        self._init()
        depth = self.vector_depth or self.candidate_pool * 2
        if self.runbook_quota is None:
            candidates = self.retrieve(query, top_k=self.candidate_pool, vector_depth=depth)
            delivered = self.rerank(query, candidates, cohere_api_key, top_k=top_k, min_score=min_score)
        else:
            pool_runbooks, delivered_runbooks = self.runbook_quota
            ranked = self.retrieve(query, top_k=len(self._docs), vector_depth=depth)
            runbooks = [r for r in ranked if r.source == "runbook"][:pool_runbooks]
            others = [r for r in ranked if r.source != "runbook"][: max(0, self.candidate_pool - len(runbooks))]
            reranked = self.rerank(
                query, runbooks + others, cohere_api_key, top_k=len(runbooks) + len(others), min_score=min_score
            )
            best_runbooks = [r for r in reranked if r.source == "runbook"][:delivered_runbooks]
            best_others = [r for r in reranked if r.source != "runbook"][: max(0, top_k - len(best_runbooks))]
            delivered = best_runbooks + best_others
        return self.cut(delivered) if cut else delivered

    def cut(self, results: list[RetrievalResult]) -> list[RetrievalResult]:
        """The precision stage: apply this retriever's cutoff to a reranked list.
        Only reranked lists are cut; a fused-order fallback is passed through."""
        if self.cutoff == "fixed" or not all(r.reranked for r in results):
            return results
        if self.cutoff == "adaptive":
            return adaptive_cut(results)
        raise ValueError(f"unknown cutoff {self.cutoff!r}")

    def retrieve(self, query: str, top_k: int = 5, vector_depth: int | None = None) -> list[RetrievalResult]:
        """Fused BM25 + vector ranking, top ``top_k`` docs. The vector leg
        contributes its top ``vector_depth`` docs (default 2 x top_k)."""
        self._init()
        assert self._bm25 is not None

        unit_scores = self._bm25.get_scores(self._tokens(query))
        bm25_ranking = self._doc_ranking(sorted(range(len(self._units)), key=lambda u: unit_scores[u], reverse=True))
        rankings: list[list[int]] = [bm25_ranking]

        if self._use_vectors and self._cohere_api_key and (self._pgvector or hasattr(self, "_qdrant_sync")):
            # Ask for enough units to cover about vector_depth distinct documents.
            units_per_doc = max(1, round(len(self._units) / max(1, len(self._docs))))
            depth = vector_depth or top_k * 2
            vec_ranking = self._doc_ranking(self._vector_ranking(query, limit=depth * units_per_doc))
            if vec_ranking:
                rankings.append(vec_ranking)
                log.info("Vector search returned %d results for RRF fusion", len(vec_ranking))

        fused = _rrf(rankings)

        results: list[RetrievalResult] = []
        for idx, score in fused[:top_k]:
            if idx >= len(self._docs):
                continue
            d = self._docs[idx]
            results.append(
                RetrievalResult(
                    doc_id=d.doc_id,
                    title=d.title,
                    content=d.content,
                    source=d.source,
                    score=score,
                    metadata=d.metadata,
                )
            )
        return results

    def _vector_ranking(self, query: str, limit: int) -> list[int]:
        """Return indexed-unit indices ranked by vector similarity, or [] on failure.

        Failures are logged at ERROR and counted. They used to be logged at
        DEBUG, which hid that the removed ``QdrantClient.search()`` call had
        been failing on every query.
        """
        try:
            query_vec = _cohere_embed([query], api_key=self._cohere_api_key, input_type="search_query")
            if not query_vec:
                self.vector_failures += 1
                log.error("Vector query failed: Cohere query embedding failed. This query is BM25-only.")
                return []
            if self._pgvector is not None:
                return self._pgvector.query(query_vec[0], limit)
            response = self._qdrant_sync.query_points(
                collection_name=self._qdrant_collection,
                query=query_vec[0],
                limit=limit,
                with_payload=False,
            )
            return [p.id for p in response.points if isinstance(p.id, int)]
        except Exception:
            self.vector_failures += 1
            log.exception("Vector query failed: the %s query raised. This query is BM25-only.", self.vector_store)
            return []

    def rerank(
        self,
        query: str,
        results: list[RetrievalResult],
        cohere_api_key: str,
        top_k: int = 5,
        min_score: float | None = None,
    ) -> list[RetrievalResult]:
        """Rerank with Cohere and drop docs scoring below ``min_score``
        (default ``self.min_rerank_score``; the eval passes 0.0 to see every score)."""
        if not cohere_api_key or not results:
            return results[:top_k]
        floor = self.min_rerank_score if min_score is None else min_score
        try:
            import cohere
            co = cohere.Client(api_key=cohere_api_key)
            response = co.rerank(
                model="rerank-english-v3.0",
                query=query,
                documents=[self._rerank_text(r) for r in results],
                top_n=top_k,
            )
            reranked = [results[hit.index] for hit in response.results]
            for i, r in enumerate(reranked):
                r.score = response.results[i].relevance_score
                r.reranked = True
            # Cohere's relevance_score is 0-1; below this, the doc is noise
            # the reranker itself flagged as irrelevant, not a real match.
            grounded = [r for r in reranked if r.score >= floor]
            if not grounded:
                log.info("All reranked docs scored below %.2f, returning none", floor)
            return grounded
        except Exception:
            self.rerank_failures += 1
            log.exception("Cohere rerank failed; returning the unreranked fused order.")
            return results[:top_k]

    def _rerank_text(self, result: RetrievalResult) -> str:
        if self.rerank_doc_chars is None:
            return result.content
        return result.content[: self.rerank_doc_chars]


_retriever: HybridRetriever | None = None


def get_retriever() -> HybridRetriever:
    """The process-wide retriever, with the VECTOR_STORE setting applied."""
    global _retriever
    if _retriever is None:
        from rootcause.core.config import get_settings

        _retriever = HybridRetriever()
        _retriever.vector_store = get_settings().vector_store
    return _retriever
