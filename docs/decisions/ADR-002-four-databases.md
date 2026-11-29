# ADR 002 — Four Databases

> **Superseded (Phase 4 of the restart):** Redis was removed (the API reads results from Postgres; a Postgres job table replaced in-process background tasks) and the vectors moved from Qdrant to Postgres with pgvector, after a parity check on the dev queries (docs/evaluation-phase3.md). The app now uses PostgreSQL and Neo4j.

## Decision
Use four separate data stores, each chosen for its access pattern.

## Breakdown
- PostgreSQL: relational records (incidents, hypotheses, feedback)
- Redis: fast ephemeral state (cache, coordination, rate limiting)
- Qdrant: vector + hybrid search (runbook retrieval)
- Neo4j: graph traversal (service dependency multi-hop)

## Why not one database
A single PostgreSQL instance could store everything but would be 
slow for vector search and unnatural for graph traversal. Each 
store is the right tool for its job.
