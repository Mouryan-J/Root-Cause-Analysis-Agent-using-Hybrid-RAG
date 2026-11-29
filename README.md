# RootCauseAnalysis

[![CI](https://github.com/Mouryan-J/RootCause/actions/workflows/ci.yml/badge.svg)](https://github.com/Mouryan-J/RootCause/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Deploy](https://img.shields.io/badge/backend-render-46E3B7.svg)](https://rootcause-api.onrender.com)
[![Frontend](https://img.shields.io/badge/frontend-vercel-black.svg)](https://root-cause-psi.vercel.app)

**Autonomous Incident RCA & Response Copilot**

A multi-agent AI system that investigates production incidents and produces ranked root cause hypotheses with evidence, automatically.

**Live demo:** https://root-cause-psi.vercel.app

---

## Features

- **Multi-agent RCA pipeline**: LangGraph supervisor routes through triage → retrieval → RCA → remediation agents in sequence
- **Hybrid RAG retrieval**: BM25 + Qdrant vector search fused with Reciprocal Rank Fusion, a runbook-first candidate pool, Cohere rerank, and an adaptive cut that sends the RCA model only the documents worth reading (Recall@1 85% on held-out queries; see [Evaluation](#evaluation))
- **Service dependency graph**: Neo4j graph of upstream/downstream service relationships, visualized on the results page
- **Ranked root causes**: 1–3 hypotheses with confidence scores (0–100%), evidence citations, and contributing factors
- **Remediation steps**: concrete, numbered fix steps referencing matched runbooks
- **Live results polling**: results page updates every 2 seconds until analysis completes
- **Incident history**: browse all past incidents with severity, status, and relative timestamps
- **LLM observability**: every agent call traced in Langfuse with token counts and cost per incident
- **Redis caching**: completed analyses cached for 30 minutes, eliminating repeat DB hits
- **CI/CD**: GitHub Actions runs ruff lint, the unit tests, and API integration tests against a real PostgreSQL on every push

---

## Evaluation

All numbers are on the **held-out test split**, which was used once per phase, after every decision had been made on the dev split. Each one comes from a committed raw file: Phase 2 baseline in [`data/eval/phase2/results/`](data/eval/phase2/results/) ([`REPORT.md`](data/eval/phase2/results/REPORT.md)), Phase 3 in [`data/eval/phase3/results/`](data/eval/phase3/results/). Method and every experiment: [`docs/evaluation-phase2.md`](docs/evaluation-phase2.md), [`docs/evaluation-phase3.md`](docs/evaluation-phase3.md).

**Retrieval.** 94 held-out queries (of 220) written like real alerts, log lines and user reports, avoiding the runbooks' own wording, over 252 documents (25 runbooks, 227 postmortems).

| Config | Phase 2 Recall@1 | Phase 3 Recall@1 | Phase 3 Recall@3 | Phase 3 MRR |
|---|---|---|---|---|
| BM25 only (fallback when Cohere is down) | 39.4% | 59.6% | 69.1% | 0.650 |
| BM25 + Qdrant vectors (RRF) | 50.0% | 59.6% | 72.3% | 0.673 |
| **Production** | 18.1% | **85.1%** | **96.8%** | **0.902** |

Production went from returning nothing for 75 of the 94 queries to always returning a short list (2.4 documents on average); on hard queries Recall@1 went from 2% to 75% (+67.0 points overall, 95% CI +57 to +77). The changes, each measured alone on dev: the reranker reads whole documents instead of their first 512 characters, the fixed 0.05 score cut-off is gone, BM25 splits identifiers like `max_connections`, runbooks get 8 of the 12 reranker candidates so postmortems cannot crowd them out, and an adaptive cut relative to each query's top score decides how many documents the RCA model sees.

**Diagnosis.** 25 held-out incidents x 3 runs. Each incident has one true cause among 3-4 tempting candidates, plus a remediation answer key (key actions a fix must include, wrong actions it must not). Full pipeline (triage, retrieval, dependency graph, RCA, remediation):

| | Top-1 | Right runbook reached the model | Remediation correct or partial | Runs with a wrong action | Evidence precision | p50 latency | Cost per run |
|---|---|---|---|---|---|---|---|
| Phase 2, Claude Haiku 4.5 | 96.0% | 61.3% | 60.0% | - | 87.7% | 21.2 s | $0.0113 |
| Phase 2, Claude Haiku 5.5 | 100.0% | 58.7% | 82.7% | 45.3% | 86.2% | 13.6 s | $0.0034 |
| **Phase 3, Claude Haiku 5.5 (current)** | **100.0%** | **85.3%** | 77.3% | 49.3% | 85.1% | 15.5 s | $0.0038 |
| Bare LLM, no retrieval (Haiku 5.5) | 100.0% | n/a | 85.3% | 18.7% | 86.2% | 10.1 s | $0.0010 |

What this shows:

- **Retrieval is fixed; diagnosis quality did not change significantly.** The right runbook now reaches the model in 85% of runs (+26.7 points, p = 0.007), but no remediation metric separates from Phase 2 on 25 incidents (correct-or-partial -5.3 points, 95% CI -14.7 to +2.7).
- **Top-1 is at its ceiling.** A bare LLM call also names the true cause in every test run, so Top-1 cannot show what retrieval or the graph add.
- **Remediation is the next bottleneck.** Retrieved runbooks push the remediation step toward their generic steps: runs with a wrong action rise from 18.7% (no documents) to 45-49% (with documents), before and after Phase 3.
- **Haiku 5.5 replaced Haiku 4.5** as the RCA model: as good or better at 30% of the cost (`MODEL_RCA` overrides it).

The judges are LLMs on a different provider from the model they grade. A 20% sample of their decisions is being hand-checked; agreement will be published with it. Earlier, smaller benchmarks are kept as history in [`docs/evaluation.md`](docs/evaluation.md).

> Reproduce: `scripts/eval_retrieval.py` and `scripts/eval_diagnosis.py` (`--experiment` / `--retrieval-experiment current --split test`); real API calls, about $1 for the Phase 3 test run.

---

## How it works

1. **Submit**: paste an incident title, affected service, severity, and raw logs into the form
2. **Triage**: the Triage agent (gpt-4o-mini) classifies severity and extracts key signals to build a search query
3. **Retrieve**: the Retrieval agent runs BM25 + Qdrant vector search in parallel, fuses the rankings with RRF, then Cohere reranks the top results; Neo4j is also queried for the service's upstream/downstream dependencies
4. **Analyze**: the RCA agent (claude-haiku) reads the retrieved runbooks and dependency context to produce 1–3 ranked root cause hypotheses with confidence scores and evidence citations
5. **Remediate**: the Remediation agent (gpt-4o-mini) writes numbered fix steps referencing the matched runbooks
6. **Result**: the page polls every 2 seconds and renders the full report once complete; the service dependency graph is visualized inline; the result is cached in Redis for 30 minutes

All past incidents are browsable in the history view.

---

## Architecture

![Architecture Diagram](docs/architecture.svg)

<details>
<summary>Mermaid diagram</summary>

```mermaid
flowchart TD
    User(["👤 User\nNext.js · Vercel"])

    subgraph API["FastAPI Backend · Render"]
        direction TB
        GW["API Gateway\nCORS · Auth · Logging"]

        subgraph LG["LangGraph Pipeline"]
            direction TB
            CO["Coordinator"]
            TR["Triage\ngpt-4o-mini"]
            RT["Retrieval\nBM25 + Qdrant + Cohere"]
            RC["RCA\nclaude-haiku"]
            RM["Remediation\ngpt-4o-mini"]

            CO --> TR --> CO
            CO --> RT --> CO
            CO --> RC --> CO
            CO --> RM --> CO
        end

        GW --> LG
    end

    subgraph DBs["Data Layer"]
        PG[("PostgreSQL\nIncident records")]
        RD[("Redis\nResult cache")]
        QD[("Qdrant Cloud\nRunbook vectors")]
        N4[("Neo4j Aura\nService graph")]
    end

    subgraph OBS["Observability"]
        LF["Langfuse\nLLM tracing"]
    end

    User -- "POST /incidents/analyze" --> GW
    RT -- "BM25 + vector search" --> QD
    RT -- "Service dependencies" --> N4
    LG -- "Store result" --> PG
    LG -- "Cache result" --> RD
    LG -- "Trace LLM calls" --> LF
    GW -- "GET /incidents/:id" --> PG
    GW -- "GET /incidents/:id (cached)" --> RD
    API -- "Results + graph" --> User
```

</details>

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16, React 19, Tailwind CSS 4, deployed on Vercel |
| Backend | Python 3.12, FastAPI, deployed on Render |
| AI orchestration | LangGraph (supervisor/worker multi-agent) |
| LLM | Claude Haiku via Anthropic API |
| RAG retrieval | BM25 (rank-bm25) + Qdrant Cloud vectors + Cohere rerank |
| Embeddings | Cohere embed-english-v3.0 |
| Database | PostgreSQL (SQLAlchemy async) |
| Cache | Redis (optional, graceful fallback) |
| Observability | OpenTelemetry + structlog |
| CI | GitHub Actions (ruff lint + pytest) |

---

## Project structure

```
rootcause/
├── src/rootcause/
│   ├── agents/          # LangGraph agents (triage, retrieval, rca, remediation, graph)
│   ├── api/             # FastAPI routes, schemas, middleware
│   ├── core/            # Config, security, telemetry (Langfuse)
│   ├── db/              # SQLAlchemy models, PostgreSQL, Redis, Neo4j clients
│   ├── evaluation/      # Eval harness: datasets, pipeline configs, judges, metrics, pricing
│   └── rag/             # Corpus loader, hybrid retriever (BM25 + Qdrant, rerank, adaptive cut), chunking
├── frontend/
│   └── src/
│       ├── app/         # Next.js pages (submit, results, history)
│       ├── components/  # ResultsPoller, ServiceGraphView, form components
│       └── lib/         # API client
├── data/
│   ├── corpus/          # 252 runbooks and postmortems (source documents)
│   └── eval/
│       ├── phase2/      # 220 retrieval queries, 50 diagnosis incidents, raw results, judge review sheet
│       ├── phase3/      # raw results of every retrieval experiment and the held-out test run
│       └── ...          # earlier, superseded eval sets
├── scripts/
│   ├── seed_graph.py    # Populates Neo4j with 11 services + 21 dependency edges
│   ├── eval_build_datasets.py  # Validates the Phase 2 datasets and assigns dev/test splits
│   ├── eval_retrieval.py       # Retrieval benchmark: bm25, bm25_rerank, hybrid, hybrid_rerank
│   ├── eval_diagnosis.py       # Diagnosis benchmark: bare LLM vs retrieval only vs full pipeline
│   ├── eval_report.py          # Raw results -> summary.json + REPORT.md
│   ├── eval_review_sheet.py    # 20% judge hand-check sample and agreement
│   └── run_eval.py, run_rca_eval.py  # earlier benchmarks (superseded)
├── docs/
│   ├── evaluation-phase2.md  # Baseline: method, datasets, judges, Phase 2 results
│   ├── evaluation-phase3.md  # Retrieval experiments, precision/recall method, held-out results
│   ├── evaluation-judges.md  # Judge prompts, verbatim
│   └── evaluation.md         # Earlier benchmarks (superseded)
└── tests/
    ├── unit/            # config, auth + CORS, retrieval, excerpts, RCA parsing/grounding/retry, Redis fallback
    └── integration/     # API tests: mocked DBs, and against a real PostgreSQL
```

---

## Running locally

**Prerequisites:** Python 3.12+, [uv](https://github.com/astral-sh/uv), Node.js 20+, Docker (for PostgreSQL and the integration tests)

```bash
# Clone
git clone https://github.com/Mouryan-J/RootCause.git
cd RootCause

# Backend
cp .env.example .env          # fill in API keys; never commit .env
uv sync --extra dev
uv run python -m rootcause.main

# Frontend (separate terminal)
cd frontend
npm install
npm run dev
```

**Environment variables** (each one is explained in `.env.example`):

| Variable | Used for |
|---|---|
| `ANTHROPIC_API_KEY` | RCA agent (Claude Haiku). Required |
| `OPENAI_API_KEY` | Triage, remediation and the eval judge (gpt-4o-mini). Required |
| `COHERE_API_KEY` | Embeddings and reranking. Without it, retrieval is BM25-only |
| `DATABASE_URL` | PostgreSQL, `postgresql+asyncpg://...`. Required |
| `QDRANT_URL`, `QDRANT_API_KEY` | Vector search. Local Docker: `http://localhost:6333`, no key. The app ignores `QDRANT_HOST`/`QDRANT_PORT` |
| `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD` | Service dependency graph |
| `APP_ENV` | `development` locally. Any other value turns on the two checks below |
| `API_SECRET_KEY` | Bearer token for `/incidents` and `/graph`. May be empty only in development; otherwise it must be 32+ characters or the server refuses to start |
| `CORS_ORIGINS` | Browser origins allowed to call the API. Defaults to `http://localhost:3000`; `*` is rejected outside development |

When `API_SECRET_KEY` is set, build the frontend with `NEXT_PUBLIC_AUTH_REQUIRED=true` so it asks for the key.

### With Docker Compose

The `api` container runs with `APP_ENV=production`, so `.env` needs `API_SECRET_KEY` (32+ characters) and `NEO4J_LOCAL_PASSWORD` (16+ characters, used for the local Neo4j container). Then:

```bash
docker compose up --build
```

All ports are bound to `127.0.0.1`, so the databases are not reachable from other machines.

---

## Running tests

```bash
uv run pytest tests/ -v
uv run ruff check src/ tests/
```

Tests never use real API keys: `tests/conftest.py` blanks every credential so nothing calls a paid API.

The real-PostgreSQL integration tests (`tests/integration/test_postgres.py`) are skipped unless `TEST_DATABASE_URL` is set. CI always sets it. To run them locally:

```bash
docker run -d --name rootcause-test-pg -e POSTGRES_HOST_AUTH_METHOD=trust \
  -e POSTGRES_DB=rootcause_test -p 127.0.0.1:55432:5432 postgres:16-alpine
TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:55432/rootcause_test uv run pytest tests/ -v
```

