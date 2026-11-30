# RootCauseAnalysis

[![CI](https://github.com/Mouryan-J/Root-Cause-Analysis-Agent-using-Hybrid-RAG/actions/workflows/ci.yml/badge.svg)](https://github.com/Mouryan-J/Root-Cause-Analysis-Agent-using-Hybrid-RAG/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Deploy to AWS](https://github.com/Mouryan-J/Root-Cause-Analysis-Agent-using-Hybrid-RAG/actions/workflows/deploy.yml/badge.svg)](https://github.com/Mouryan-J/Root-Cause-Analysis-Agent-using-Hybrid-RAG/actions/workflows/deploy.yml)

**Autonomous Incident RCA & Response Copilot**

A multi-agent AI system that investigates production incidents and produces ranked root cause hypotheses with evidence, automatically.

**Live demo:** https://d12kg3nspxok7d.cloudfront.net (AWS, behind CloudFront). Anyone can run a few analyses a day, or open a sample incident. The server is sometimes stopped to save cost; if the link does not load, it is paused.

From the live demo, the sample "Payment latency after a cache failover" (analysed in 21 seconds):

| Start from a sample, or paste an incident and its logs | Each step reports its progress while the analysis runs |
|---|---|
| ![The incident form with four sample incidents and the payment latency sample loaded](docs/screenshots/home.jpg) | ![The results page while running: triage in progress, retrieval, root cause analysis and remediation pending](docs/screenshots/live-progress.jpg) |
| **Ranked root causes, each with a confidence and the evidence behind it** | **Contributing factors and remediation steps, with feedback buttons** |
| ![Two ranked root causes at 90% and 70%: a cache failover to a smaller node causing evictions and three times the database load, with each claim linked to a log line or metric](docs/screenshots/root-causes.jpg) | ![Five contributing factors and eight remediation steps, the first restoring the cache's 4 GB memory limit](docs/screenshots/fix-plan.jpg) |

---

## Features

- **Multi-agent RCA pipeline**: LangGraph supervisor routes through triage → retrieval → RCA → remediation agents in sequence
- **Worker with a Postgres job queue**: the API stores the incident and a job in one transaction; a separate worker claims jobs with `FOR UPDATE SKIP LOCKED` and a lease, so a job survives a worker restart or crash, and a failed attempt is retried (up to 3)
- **Live progress**: each agent step shows as pending, running or done, with its duration and a one-line result, while the analysis runs
- **Clickable evidence and documents**: every piece of evidence links to its source (the log line, metric, graph edge or runbook it quotes); the runbooks and postmortems the analysis used open in a side panel
- **Log file upload and sample incidents**: upload a log file of up to 1,000,000 characters (the agents read an excerpt that keeps the error and warning lines), or start from a sample incident
- **Feedback**: thumbs up/down on the analysis, each root cause and each remediation step, with an optional note
- **Hybrid RAG retrieval**: BM25 + pgvector search fused with Reciprocal Rank Fusion, a runbook-first candidate pool, Cohere rerank, and an adaptive cut that sends the RCA model only the documents worth reading (Recall@1 85% on held-out queries; see [Evaluation](#evaluation))
- **Service dependency graph**: Neo4j graph of upstream/downstream service relationships, visualized on the results page
- **Ranked root causes**: 1–3 hypotheses with confidence scores (0–100%), evidence citations, and contributing factors
- **Incident history**: browse all past incidents with severity, status, and relative timestamps
- **LLM observability**: every agent call traced in Langfuse with token counts and cost per incident
- **Small footprint**: Postgres holds incidents, jobs, feedback and the vectors (pgvector), and Neo4j the service graph; there is no Redis or separate vector database
- **CI/CD**: GitHub Actions runs ruff lint, the unit tests, and the queue, worker and API tests against a real PostgreSQL with pgvector on every push

---

## Before and after the rebuild

The project was rebuilt phase by phase in November 2026. "Before" is the original system measured on the rebuilt benchmark (the Phase 2 baseline, Claude Haiku 4.5); "after" is what runs now. Every quality number is on the held-out test split and comes from a committed raw result file (see [Evaluation](#evaluation)).

| Quality (held-out test split) | Before | After |
|---|---|---|
| Retrieval Recall@1, 94 queries | 18.1% (75 queries returned nothing) | **85.1%** (Recall@3 96.8%) |
| Right runbook reached the RCA model | 61.3% of runs | **89.3%** |
| True root cause ranked first (Top-1) | 96.0% | **100.0%** (a bare LLM call also scores 100%) |
| Remediation correct or partial | 60.0% | **88.0%** |
| Remediation key actions covered | 0.404 (Phase 2 pipeline on Haiku 5.5) | **0.549** |
| Wrong rollbacks, 16-incident rollback set | 27.1% (remediation v2) | **12.5%** (v3, current) |
| Median time / cost per analysis | 21.2 s / $0.0113 | **15.7 s / $0.0039** |

Diagnosis rows are 25 incidents x 3 runs. The after column is the last version run on the test split (remediation v2); the current v3 was checked once on a separate 16-incident set because the test split had already been used. The original README reported 96% Recall@1 on 50 queries that reused each runbook's own wording; on realistic queries the same retriever scored 18.1%.

| How it runs | Before | After |
|---|---|---|
| Hosting | Render (API, free tier that sleeps) and Vercel (frontend) | One AWS EC2 server behind CloudFront HTTPS, defined in Terraform; rebuilt from scratch with the database restored row for row |
| Running an analysis | FastAPI background task inside the API process, lost on a restart | Postgres job queue and a separate worker; a job survives a worker restart, with live progress per step |
| Data services | Postgres, Redis, Qdrant, Neo4j | Postgres with pgvector (same rankings as Qdrant on 126 of 126 dev queries), Neo4j optional |
| Deploys and secrets | Platform auto-deploy; keys in the platform's dashboard | GitHub Actions with short-lived OIDC credentials, no stored AWS keys; secrets encrypted in Parameter Store |
| Exposure | API open to the internet | Only CloudFront reaches the server; no SSH or admin port; daily visitor limits; owner key |
| Backups | none | `pg_dump` to S3, kept 30 days; restore tested |
| Running cost | $0 (free tiers) | About $21 a month on AWS plus about $0.004 per analysis |

---

## Evaluation

All numbers are on the **held-out test split**, which was used once per phase, after every decision had been made on the dev split. Each one comes from a committed raw file: Phase 2 baseline in [`data/eval/phase2/results/`](data/eval/phase2/results/) ([`REPORT.md`](data/eval/phase2/results/REPORT.md)), Phase 3 in [`data/eval/phase3/results/`](data/eval/phase3/results/), the remediation change in [`data/eval/remediation/results/`](data/eval/remediation/results/). Method and every experiment: [`docs/evaluation-phase2.md`](docs/evaluation-phase2.md), [`docs/evaluation-phase3.md`](docs/evaluation-phase3.md), [`docs/evaluation-remediation.md`](docs/evaluation-remediation.md).

**Retrieval.** 94 held-out queries (of 220) written like real alerts, log lines and user reports, avoiding the runbooks' own wording, over 252 documents (25 runbooks, 227 postmortems).

| Config | Phase 2 Recall@1 | Phase 3 Recall@1 | Phase 3 Recall@3 | Phase 3 MRR |
|---|---|---|---|---|
| BM25 only (fallback when Cohere is down) | 39.4% | 59.6% | 69.1% | 0.650 |
| BM25 + Qdrant vectors (RRF) | 50.0% | 59.6% | 72.3% | 0.673 |
| **Production** | 18.1% | **85.1%** | **96.8%** | **0.902** |

Production went from returning nothing for 75 of the 94 queries to always returning a short list (2.4 documents on average); on hard queries Recall@1 went from 2% to 75% (+67.0 points overall, 95% CI +57 to +77). The changes, each measured alone on dev: the reranker reads whole documents instead of their first 512 characters, the fixed 0.05 score cut-off is gone, BM25 splits identifiers like `max_connections`, runbooks get 8 of the 12 reranker candidates so postmortems cannot crowd them out, and an adaptive cut relative to each query's top score decides how many documents the RCA model sees.

**Diagnosis.** 25 held-out incidents x 3 runs. Each incident has one true cause among 3-4 tempting candidates, plus a remediation answer key (key actions a fix must include, wrong actions it must not). How the full pipeline (triage, retrieval, dependency graph, RCA, remediation) changed, version by version, on the same test incidents:

| | Top-1 | Right runbook reached the model | Remediation correct or partial | Runs with a wrong action | Evidence precision | p50 latency | Cost per run |
|---|---|---|---|---|---|---|---|
| Phase 2, Claude Haiku 4.5 (the original system) | 96.0% | 61.3% | 60.0% | not recorded | 87.7% | 21.2 s | $0.0113 |
| Phase 2, Claude Haiku 5.5 | 100.0% | 58.7% | 82.7% | 45.3% | 86.2% | 13.6 s | $0.0034 |
| Phase 3, Claude Haiku 5.5 (retrieval fixed) | 100.0% | 85.3% | 77.3% | 49.3% | 85.1% | 15.5 s | $0.0038 |
| **Remediation v2, Claude Haiku 5.5** | **100.0%** | **89.3%** | **88.0%** | 42.7% | 84.5% | 15.7 s | $0.0039 |

**Full system vs a bare LLM, like for like.** A bare LLM call (RCA and remediation only: no triage, retrieval or graph) also scores 100% Top-1 on the test incidents, so Top-1 cannot show what the pipeline adds; the fix plans can. Both below use the current remediation step (v3) and Claude Haiku 5.5, on the same incidents: the dev split (v3 was designed on it) and a 16-incident rollback set built afterwards and run once.

| | Top-1 | Remediation correct or partial | Key actions covered | Runs with a wrong action | p50 latency | Cost per run |
|---|---|---|---|---|---|---|
| Full system, dev (25 x 3) | 100.0% | **96.0%** | **0.651** | 21.3% | 16.2 s | $0.0039 |
| Bare LLM, dev (25 x 3) | 98.7% | 85.3% | 0.560 | 24.0% | 9.4 s | $0.0012 |
| Full system, rollback set (16 x 3) | 97.9% | 93.8% | **0.568** | 25.0% | 16.1 s | $0.0042 |
| Bare LLM, rollback set (16 x 3) | 97.9% | 93.8% | 0.488 | 22.9% | 9.8 s | $0.0013 |

On dev the full system's plans are clearly better (correct or partial +10.7 points, p = 0.008; key actions +0.091, p = 0.033) without more wrong actions. On the rollback set the key-action gain points the same way but is not significant at 16 incidents (it is where the deploy is the cause: 0.656 vs 0.500, p = 0.031), and where the deploy is a distractor the bare LLM includes the real fix more often (83% vs 54% of runs). The bare LLM is about 40% faster at a third of the cost. Details: [`docs/evaluation-remediation.md`](docs/evaluation-remediation.md#full-system-vs-bare-llm-same-remediation-step-v3).

What this shows:

- **Retrieval is fixed; diagnosis quality did not change significantly.** The right runbook now reaches the model in 85% of runs (+26.7 points, p = 0.007), but no remediation metric separates from Phase 2 on 25 incidents (correct-or-partial -5.3 points, 95% CI -14.7 to +2.7).
- **Remediation now fits the incident, but is still the weakest step.** With the original remediation step, retrieved runbooks pushed plans toward their generic steps (runs with a wrong action: 18.7% for a bare LLM, 45-49% for the full system); with the current step on both sides that gap is gone (table above), but about 1 run in 4 still includes a wrong action. The remediation step now sees the incident's description, metrics and cited evidence, treats runbook commands as examples to adapt, and acts only on confirmed causes. Plans cover 0.55 of the answer key's key actions instead of 0.38 (+0.17, p = 0.007, held-out test); wrong actions are not significantly lower (42.7%), because wrong rollbacks rose from 8.0% to 22.7% of runs, mostly of a deploy that only a secondary cause (0.50-0.60 confidence) blamed. The current version (v3) lets only the primary cause call for a rollback. The test split was already used, so v3 was checked on a new 16-incident held-out set built for this: wrong rollbacks fell from 27.1% to 12.5% of runs (from 45.8% to 20.8% where the deploy is a distractor), while the correct rollback stayed in every run where the deploy is the cause (100%, v2 91.7%); a small set, so consistent but not significant (p = 0.13). Details: [`docs/evaluation-remediation.md`](docs/evaluation-remediation.md).
- **Haiku 5.5 replaced Haiku 4.5** as the RCA model: as good or better at 30% of the cost (`MODEL_RCA` overrides it).

The judges are LLMs on a different provider from the model they grade. A 20% sample of their decisions is being hand-checked; agreement will be published with it. Earlier, smaller benchmarks are kept as history in [`docs/evaluation.md`](docs/evaluation.md).

> Reproduce: `scripts/eval_retrieval.py` and `scripts/eval_diagnosis.py` (`--experiment` / `--retrieval-experiment current --split test`); real API calls, about $1 for the Phase 3 test run.

---

## How it works

1. **Submit**: enter the incident (title, service, severity, description), paste or upload its logs, or pick a sample. The API saves the incident and queues a job in Postgres and returns at once
2. **Claim**: a worker (`python -m rootcause.worker`) takes the job with a lease it keeps renewing; if the worker stops, the job goes back to the queue
3. **Triage**: the Triage agent (gpt-4o-mini) classifies the incident and extracts key signals to build a search query
4. **Retrieve**: BM25 and pgvector search, fused with RRF; 8 runbooks and 4 postmortems go to the Cohere reranker, and an adaptive cut keeps the documents worth reading. Neo4j adds the service's upstream/downstream dependencies
5. **Analyze**: the RCA agent (Claude Haiku 5.5) reads the incident, documents and dependencies and writes 1–3 ranked root-cause hypotheses with evidence; evidence that matches no real input is dropped, and the rest is linked to its source
6. **Remediate**: the Remediation agent (gpt-4o-mini) writes numbered fix steps
7. **Result**: the page polls every second, showing each step as it runs, then the full report with clickable evidence, the documents used, the dependency graph and feedback buttons

All past incidents are browsable in the history view.

---

## Architecture

![RootCause architecture: visitors reach CloudFront over HTTPS; CloudFront forwards to one EC2 server running the Next.js frontend, the FastAPI API, the LangGraph worker and PostgreSQL with pgvector; the worker calls Anthropic, OpenAI, Cohere, Langfuse and optionally Neo4j; GitHub Actions deploys through an OIDC-scoped IAM role to ECR, S3 and Systems Manager](docs/architecture.png)

The diagram is code ([`docs/architecture.py`](docs/architecture.py), using the `diagrams` library); re-render it when the setup changes. Inside the API and the worker:

```mermaid
flowchart TD
    User(["👤 User\nNext.js frontend"])

    subgraph API["FastAPI API"]
        GW["Routes\nCORS · Auth · Logging"]
    end

    subgraph WK["Worker · python -m rootcause.worker"]
        direction TB
        CL["Claim job\nSKIP LOCKED + lease"]
        subgraph LG["LangGraph Pipeline"]
            direction TB
            CO["Coordinator"]
            TR["Triage\ngpt-4o-mini"]
            RT["Retrieval\nBM25 + pgvector + Cohere rerank"]
            RC["RCA\nClaude Haiku 5.5"]
            RM["Remediation\ngpt-4o-mini"]
            CO --> TR --> CO
            CO --> RT --> CO
            CO --> RC --> CO
            CO --> RM --> CO
        end
        CL --> LG
    end

    subgraph DBs["Data Layer"]
        PG[("PostgreSQL + pgvector\nincidents · jobs · feedback · vectors")]
        N4[("Neo4j\nService graph")]
    end

    LF["Langfuse\nLLM tracing"]

    User -- "POST /incidents/analyze" --> GW
    GW -- "incident + job (one transaction)" --> PG
    CL -- "claim · progress · results" --> PG
    RT -- "vector search" --> PG
    RT -- "service dependencies" --> N4
    LG -- "trace LLM calls" --> LF
    User -- "GET /incidents/:id (polls progress)" --> GW
    GW -- "read" --> PG
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16, React 19, Tailwind CSS 4 (standalone Docker image) |
| Backend | Python 3.12, FastAPI API + a separate analysis worker |
| Job queue | PostgreSQL table, `FOR UPDATE SKIP LOCKED`, leases, retries |
| AI orchestration | LangGraph (supervisor/worker multi-agent) |
| LLM | Claude Haiku 5.5 (RCA), gpt-4o-mini (triage, remediation) |
| RAG retrieval | BM25 (rank-bm25) + pgvector + Cohere rerank |
| Embeddings | Cohere embed-english-v3.0 |
| Database | PostgreSQL 16 with pgvector (SQLAlchemy async, psycopg for vectors) |
| Graph | Neo4j |
| Observability | Langfuse, OpenTelemetry, structlog |
| Local stack | Docker Compose, every port bound to 127.0.0.1 |
| CI | GitHub Actions (ruff lint + pytest against Postgres with pgvector) |

---

## Project structure

```
rootcause/
├── src/rootcause/
│   ├── agents/          # LangGraph agents (triage, retrieval, rca, remediation, graph), log excerpts
│   ├── api/             # FastAPI routes (incidents, feedback, documents, samples), schemas
│   ├── core/            # Config, security, telemetry (Langfuse)
│   ├── db/              # SQLAlchemy models (incidents, jobs, feedback), PostgreSQL, Neo4j
│   ├── jobs/            # Postgres job queue and the analysis worker
│   ├── evaluation/      # Eval harness: datasets, pipeline configs, judges, metrics, pricing
│   ├── rag/             # Corpus loader, hybrid retriever (BM25 + pgvector, rerank, adaptive cut)
│   └── worker.py        # python -m rootcause.worker
├── frontend/
│   ├── Dockerfile       # standalone Next.js image
│   └── src/
│       ├── app/         # Next.js pages (submit, results, history)
│       ├── components/  # ResultsPoller, ProgressSteps, LogViewer, DocumentViewer, FeedbackButtons, ...
│       └── lib/         # API client
├── data/
│   ├── runbooks/, postmortems/  # 25 runbooks and 227 postmortems (source documents)
│   ├── samples/         # sample incidents offered on the submit page (dev-split incidents)
│   └── eval/
│       ├── phase2/      # 220 retrieval queries, 50 diagnosis incidents, raw results, judge review sheet
│       ├── phase3/      # raw results of every retrieval experiment and the held-out test run
│       └── ...          # earlier, superseded eval sets
├── infra/
│   ├── terraform/       # AWS: VPC, EC2 (no inbound ports), IAM, ECR, S3 backups, budget, GitHub OIDC
│   └── server/          # what runs on the server: Compose file, deploy, backup, restore
├── scripts/
│   ├── aws/             # start, stop, connect (port forward), deploy, backup, restore, verify, set-secrets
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
    ├── unit/            # config, auth + CORS, retrieval, excerpts, RCA grounding, evidence links, progress, deploy config
    └── integration/     # API with mocked DBs; queue, worker, feedback and pgvector against a real PostgreSQL
```

---

## Running locally

The simplest way is Docker Compose (below). To run the pieces yourself:

**Prerequisites:** Python 3.12+, [uv](https://github.com/astral-sh/uv), Node.js 20+, Docker (for PostgreSQL with pgvector, Neo4j and the integration tests)

```bash
# Clone
git clone https://github.com/Mouryan-J/Root-Cause-Analysis-Agent-using-Hybrid-RAG.git
cd Root-Cause-Analysis-Agent-using-Hybrid-RAG

# Backend: the API and the worker are separate processes
cp .env.example .env          # fill in API keys; never commit .env
uv sync --extra dev
uv run python -m rootcause.main      # API on :8000
uv run python -m rootcause.worker    # worker (separate terminal); without it, incidents stay queued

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
| `DATABASE_URL` | PostgreSQL, `postgresql+asyncpg://...`, with the pgvector extension available (image `pgvector/pgvector:pg16`). Required |
| `VECTOR_STORE` | `pgvector` (default: vectors in `DATABASE_URL`'s Postgres, built automatically) or `qdrant` |
| `QDRANT_URL`, `QDRANT_API_KEY` | Only with `VECTOR_STORE=qdrant`. The app ignores `QDRANT_HOST`/`QDRANT_PORT` |
| `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD` | Service dependency graph |
| `APP_ENV` | `development` locally. Any other value turns on the two checks below |
| `API_SECRET_KEY` | Bearer token for `/incidents` and `/graph`. May be empty only in development; otherwise it must be 32+ characters or the server refuses to start |
| `CORS_ORIGINS` | Browser origins allowed to call the API. Defaults to `http://localhost:3000`; `*` is rejected outside development |

When `API_SECRET_KEY` is set, build the frontend with `NEXT_PUBLIC_AUTH_REQUIRED=true` so it asks for the key.

### With Docker Compose

One command starts Postgres (with pgvector), Neo4j, a one-off job that seeds the dependency graph, the API, the worker and the frontend. Add these to `.env` first:

| Variable | Value |
|---|---|
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `COHERE_API_KEY` | your keys (used by the worker) |
| `API_SECRET_KEY` | 32+ characters; the API runs with `APP_ENV=production` |
| `POSTGRES_LOCAL_PASSWORD` | 16+ letters and digits, for the Postgres container |
| `NEO4J_LOCAL_PASSWORD` | 16+ characters, for the Neo4j container |

```bash
docker compose up --build -d
```

Open http://localhost:3000, paste `API_SECRET_KEY` when the page asks for it, and pick a sample incident. The first start embeds the 252 documents into pgvector (one Cohere call); later starts reuse the index unless the documents change. Stopping the worker (`docker compose stop worker`) hands its current job back to the queue; it resumes when a worker starts again.

All ports are bound to `127.0.0.1`, so nothing is reachable from other machines. The passwords apply only when the volumes are first created; `docker compose down -v` removes the data to start over.

### AWS deployment (public demo)

One EC2 server (Terraform in `infra/terraform/`) runs the same stack behind a CloudFront HTTPS link. The server accepts only CloudFront (and the API checks CloudFront's secret header); visitors can run analyses within daily limits per IP and in total, see only their own incidents and the featured ones, and the owner signs in with the API key for full access. Admin is Session Manager only, GitHub Actions deploys with short-lived OIDC credentials, secrets live in Parameter Store and backups in S3. Setup, protections, costs (about $21 a month for AWS running 24/7, an estimate) and scripts: [`docs/deploy-aws.md`](docs/deploy-aws.md). `public_access = false` makes it private (Session Manager port forwarding only).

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
  -e POSTGRES_DB=rootcause_test -p 127.0.0.1:55432:5432 pgvector/pgvector:pg16
TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:55432/rootcause_test uv run pytest tests/ -v
```

The tables are truncated before each test, so use a database that holds nothing else.

