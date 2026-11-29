"""Phase 3 retrieval experiments, shared by the retrieval and diagnosis evals.

Each experiment is a set of HybridRetriever settings. An adopted experiment
becomes the production default, so every entry pins all the settings it was
measured with, and every results file records them in its _meta. (The first
dev run, retrieval_baseline_dev.jsonl, used the Phase 2 production settings.)
"""
from __future__ import annotations

# Every entry below is fully specified (all SETTING_NAMES), built from these
# bases, so re-running an old experiment never inherits a later default.
PHASE2_PRODUCTION: dict = {
    "rerank_doc_chars": 512,
    "min_rerank_score": 0.05,
    "tokenizer": "whitespace",
    "index_unit": "document",
    "candidate_pool": 12,
    "vector_depth": None,
    "runbook_quota": None,
    "cutoff": "fixed",
    "vector_store": "qdrant",  # every Phase 2 and Phase 3 run used Qdrant
}
# 1-3 applied in turn: the base that experiments 4-7 changed one thing on.
AFTER_EXP3: dict = {**PHASE2_PRODUCTION, "rerank_doc_chars": None, "min_rerank_score": 0.0, "tokenizer": "words"}
# Experiment 7, adopted after the dev diagnosis check; the Phase 3 held-out test
# ran on exactly these settings (its results files call them "current").
PHASE3_FINAL: dict = {**AFTER_EXP3, "runbook_quota": (8, 4), "cutoff": "adaptive"}
# Production now: Phase 3 with the vectors in Postgres (pgvector) instead of Qdrant.
CURRENT: dict = {**PHASE3_FINAL, "vector_store": "pgvector"}

EXPERIMENTS: dict[str, dict] = {
    "current": CURRENT,
    "phase3_final": PHASE3_FINAL,
    "after_exp3": AFTER_EXP3,
    "phase2_production": PHASE2_PRODUCTION,
    # 1 (adopted): the reranker sees the whole document instead of 512 chars.
    "rerank_full_doc": {**PHASE2_PRODUCTION, "rerank_doc_chars": None},
    # 2 (adopted, from experiment 1's floor sweep): no score floor.
    "rerank_no_floor": {**PHASE2_PRODUCTION, "rerank_doc_chars": None, "min_rerank_score": 0.0},
    # 3 (adopted): BM25 tokenizer that strips punctuation and splits identifiers.
    "bm25_words": AFTER_EXP3,
    # 4 (not adopted): index each "##" section instead of whole documents.
    "sections": {**AFTER_EXP3, "index_unit": "section"},
    # 5 (superseded by 7): reserve 8 of the 12 reranker candidates and 4 of the 6 delivered docs for
    # runbooks (best runbooks first); postmortems fill the rest.
    "runbook_quota": {**AFTER_EXP3, "runbook_quota": (8, 4)},
    # 6 (not adopted): the reranker scores 30 fused candidates instead of 12 (vector depth held at 24).
    "pool30": {**AFTER_EXP3, "candidate_pool": 30, "vector_depth": 24},
    # 7 (adopted): experiment 5 plus the adaptive cut (precision stage).
    "quota_adaptive": PHASE3_FINAL,
    # Phase 4: the same retrieval with the vectors in pgvector; expected to match Qdrant.
    "pgvector": CURRENT,
}

SETTING_NAMES = tuple(CURRENT)


def apply_experiment(retriever, name: str | None) -> dict:
    """Set ``name``'s settings on a not-yet-initialized retriever; returns them."""
    settings = EXPERIMENTS[name] if name else {}
    for attr, value in settings.items():
        if not hasattr(retriever, attr):
            raise ValueError(f"experiment {name!r} sets unknown retriever attribute {attr!r}")
        setattr(retriever, attr, value)
    return settings


def retriever_settings(retriever) -> dict:
    """The retrieval settings actually in effect, for a results file's _meta."""
    return {name: getattr(retriever, name) for name in SETTING_NAMES}
