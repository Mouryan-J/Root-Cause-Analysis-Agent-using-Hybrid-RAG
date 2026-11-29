"""Dense vectors in Postgres with pgvector, for the retriever's vector leg.

One table per index (``rag_vectors_<unit>``) holds a vector per indexed unit
(whole document or section). A fingerprint of the corpus text and the embedding
settings is stored with it: when the runbooks, the postmortems or the
embedding model change, the index is rebuilt on the next start; otherwise it is
reused. An advisory lock keeps two processes (the API and the worker, or two
workers) from building it at once.

Search is exact (a sequential scan with cosine distance), which for a few
hundred vectors takes milliseconds and is at least as accurate as an
approximate (HNSW) index.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence

import psycopg

from rootcause.core.logging import get_logger

log = get_logger(__name__)

INDEX_LOCK_ID = 727_102


def psycopg_dsn(database_url: str) -> str:
    """postgresql+asyncpg://... (SQLAlchemy) -> postgresql://... (psycopg)."""
    scheme, sep, rest = database_url.partition("://")
    return f"{scheme.split('+')[0]}{sep}{rest}" if sep else database_url


def vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def index_fingerprint(texts: Sequence[str], embedding_id: str) -> str:
    digest = hashlib.sha256(embedding_id.encode())
    for text_ in texts:
        digest.update(b"\x00")
        digest.update(text_.encode())
    return digest.hexdigest()


class PgVectorStore:
    def __init__(self, database_url: str, name: str = "document") -> None:
        if not name.isidentifier():
            raise ValueError(f"bad index name {name!r}")
        self.dsn = psycopg_dsn(database_url)
        self.name = name
        self.table = f"rag_vectors_{name}"

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self.dsn, autocommit=True, connect_timeout=10)

    def ensure_index(
        self,
        doc_ids: Sequence[str],
        texts: Sequence[str],
        embed: Callable[[list[str]], list[list[float]] | None],
        embedding_id: str,
    ) -> bool:
        """Build the index unless an up-to-date one exists. Unit i gets id i.
        Returns False if embedding failed (vector search should stay off)."""
        fingerprint = index_fingerprint(texts, embedding_id)
        with self._connect() as conn:
            conn.execute("SELECT pg_advisory_lock(%s)", (INDEX_LOCK_ID,))
            try:
                conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS rag_index_meta ("
                    " name text PRIMARY KEY, fingerprint text NOT NULL, dim int NOT NULL,"
                    " n_units int NOT NULL, built_at timestamptz NOT NULL DEFAULT now())"
                )
                row = conn.execute("SELECT fingerprint FROM rag_index_meta WHERE name = %s", (self.name,)).fetchone()
                if row and row[0] == fingerprint:
                    log.info("pgvector_index_reused", index=self.name, units=len(texts))
                    return True
                log.info("pgvector_index_building", index=self.name, units=len(texts))
                vectors = embed(list(texts))
                if not vectors or len(vectors) != len(texts):
                    log.error("pgvector_index_embedding_failed", index=self.name)
                    return False
                dim = len(vectors[0])
                with conn.transaction():
                    conn.execute(f"DROP TABLE IF EXISTS {self.table}")
                    conn.execute(
                        f"CREATE TABLE {self.table} ("
                        f" unit_id int PRIMARY KEY, doc_id text NOT NULL, embedding vector({dim}) NOT NULL)"
                    )
                    with conn.cursor() as cur:
                        cur.executemany(
                            f"INSERT INTO {self.table} (unit_id, doc_id, embedding) VALUES (%s, %s, %s::vector)",
                            [(i, doc_ids[i], vector_literal(v)) for i, v in enumerate(vectors)],
                        )
                    conn.execute(
                        "INSERT INTO rag_index_meta (name, fingerprint, dim, n_units) VALUES (%s, %s, %s, %s)"
                        " ON CONFLICT (name) DO UPDATE SET fingerprint = EXCLUDED.fingerprint,"
                        " dim = EXCLUDED.dim, n_units = EXCLUDED.n_units, built_at = now()",
                        (self.name, fingerprint, dim, len(texts)),
                    )
                log.info("pgvector_index_built", index=self.name, units=len(texts), dim=dim)
                return True
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (INDEX_LOCK_ID,))

    def query(self, vector: Sequence[float], limit: int) -> list[int]:
        """Unit ids, nearest first (cosine distance)."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT unit_id FROM {self.table} ORDER BY embedding <=> %s::vector LIMIT %s",
                (vector_literal(vector), limit),
            ).fetchall()
        return [r[0] for r in rows]
