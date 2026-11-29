"""
Hybrid retriever: BM25 + Qdrant Cloud dense vectors, fused with RRF,
then optional Cohere reranking. Falls back to BM25-only if Qdrant/Cohere
embeddings are unavailable.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from rank_bm25 import BM25Okapi

from rootcause.rag.loader import Document, load_corpus

log = logging.getLogger(__name__)

# Cohere relevance_score below this means the reranker itself judged the
# doc irrelevant to the query; passing it to the RCA model is just noise.
MIN_RERANK_SCORE = 0.05


@dataclass
class RetrievalResult:
    doc_id: str
    title: str
    content: str
    source: str
    score: float
    metadata: dict


def _tokenize(text: str) -> list[str]:
    return text.lower().split()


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

    def _init(self) -> None:
        if self._initialized:
            return
        log.info("Initializing retriever corpus...")
        self._docs = load_corpus()
        self._bm25 = BM25Okapi([_tokenize(d.content) for d in self._docs])
        log.info("Loaded %d documents into BM25", len(self._docs))
        self._try_init_vectors()
        self._initialized = True

    def _try_init_vectors(self) -> None:
        try:
            from qdrant_client import QdrantClient
            from qdrant_client.models import Distance, PointStruct, VectorParams

            from rootcause.core.config import get_settings

            settings = get_settings()
            if not settings.qdrant_url or not settings.cohere_api_key:
                log.warning(
                    "Vector search disabled: QDRANT_URL or COHERE_API_KEY is not set. "
                    "Retrieval is BM25-only."
                )
                return

            self._cohere_api_key = settings.cohere_api_key

            # Use sync client in background thread
            client = QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key or None)
            collections = client.get_collections()
            existing = [c.name for c in collections.collections]

            if self._qdrant_collection not in existing:
                log.info("Indexing %d docs into Qdrant Cloud via Cohere embeddings...", len(self._docs))
                embeddings = _cohere_embed(
                    [d.content[:2048] for d in self._docs],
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
                        id=i,
                        vector=embeddings[i],
                        payload={"doc_id": self._docs[i].doc_id, "title": self._docs[i].title},
                    )
                    for i in range(len(self._docs))
                ]
                client.upsert(collection_name=self._qdrant_collection, points=points)
                log.info("Qdrant Cloud vector index ready (%d docs)", len(self._docs))
            else:
                log.info("Qdrant Cloud collection already exists — reusing")

            self._qdrant_sync = client
            self._use_vectors = True

        except Exception:
            log.exception("Vector search disabled: Qdrant setup failed. Retrieval is BM25-only.")
            self._use_vectors = False

    def retrieve(self, query: str, top_k: int = 5) -> list[RetrievalResult]:
        self._init()
        assert self._bm25 is not None

        bm25_scores = self._bm25.get_scores(_tokenize(query))
        bm25_ranking = sorted(range(len(self._docs)), key=lambda i: bm25_scores[i], reverse=True)
        rankings: list[list[int]] = [bm25_ranking]

        if self._use_vectors and self._cohere_api_key and hasattr(self, "_qdrant_sync"):
            vec_ranking = self._vector_ranking(query, limit=top_k * 2)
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
        """Return corpus indices ranked by vector similarity, or [] on failure.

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
            response = self._qdrant_sync.query_points(
                collection_name=self._qdrant_collection,
                query=query_vec[0],
                limit=limit,
                with_payload=False,
            )
            return [p.id for p in response.points if isinstance(p.id, int)]
        except Exception:
            self.vector_failures += 1
            log.exception("Vector query failed: Qdrant query_points raised. This query is BM25-only.")
            return []

    def rerank(self, query: str, results: list[RetrievalResult], cohere_api_key: str, top_k: int = 5) -> list[RetrievalResult]:
        if not cohere_api_key or not results:
            return results[:top_k]
        try:
            import cohere
            co = cohere.Client(api_key=cohere_api_key)
            response = co.rerank(
                model="rerank-english-v3.0",
                query=query,
                documents=[r.content[:512] for r in results],
                top_n=top_k,
            )
            reranked = [results[hit.index] for hit in response.results]
            for i, r in enumerate(reranked):
                r.score = response.results[i].relevance_score
            # Cohere's relevance_score is 0-1; below this, the doc is noise
            # the reranker itself flagged as irrelevant, not a real match.
            grounded = [r for r in reranked if r.score >= MIN_RERANK_SCORE]
            if not grounded:
                log.info("All reranked docs scored below %.2f, returning none", MIN_RERANK_SCORE)
            return grounded
        except Exception:
            self.rerank_failures += 1
            log.exception("Cohere rerank failed; returning the unreranked fused order.")
            return results[:top_k]


_retriever: HybridRetriever | None = None


def get_retriever() -> HybridRetriever:
    global _retriever
    if _retriever is None:
        _retriever = HybridRetriever()
    return _retriever
