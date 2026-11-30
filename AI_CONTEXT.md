# AI_CONTEXT.md — RootCause

> Read this first. It says what exists, how it fits together, and where the
> evidence for each decision lives. The README has the full picture.

## Project
Incident root-cause analysis and response copilot: a LangGraph pipeline
(triage → hybrid RAG retrieval → Claude RCA → remediation) behind a FastAPI API,
a Postgres job queue with a separate worker, and a Next.js frontend. Runs as a
public demo on AWS.

## Status
Rebuilt phase by phase in November 2026: bug fixes, a new evaluation (held-out
test split), retrieval improvements, the worker and product features, the AWS
deployment, and a remediation step that fits the incident. Current work: the
write-up (README, diagram, demo).

## Layout
| Path | What |
|------|------|
| `src/rootcause/api/` | FastAPI app. Routes: `/incidents` (analyze, list, quota, result, featured, feedback), `/samples`, `/documents/{id}`, `/graph/{service}`, `/health`. Public mode (visitor limits, CloudFront origin check) and the owner API key |
| `src/rootcause/jobs/` | Postgres job queue (`FOR UPDATE SKIP LOCKED`, leases, retries with backoff) and the worker loop; run with `python -m rootcause.worker` |
| `src/rootcause/agents/` | The LangGraph pipeline: triage, retrieval, rca, remediation, log excerpts; entry point `run_analysis` |
| `src/rootcause/rag/` | Hybrid retriever: BM25 + pgvector fused with RRF, Cohere rerank, runbook quota, adaptive cut; corpus loader |
| `src/rootcause/db/` | Postgres (incidents, analysis_jobs, feedback, vectors) and the Neo4j client (optional service graph) |
| `src/rootcause/core/` | Settings, logging, API-key and public-mode security, telemetry (OpenTelemetry, Langfuse) |
| `src/rootcause/evaluation/` | Eval datasets, metrics (bootstrap intervals, sign-flip tests), judges, pricing, run metadata |
| `scripts/` | Eval runners and reports (`eval_retrieval.py`, `eval_diagnosis.py`, `eval_report.py`, `eval_remediation_report.py`), `seed_graph.py`, `fetch_postmortems.py`; `scripts/aws/` has the PowerShell operations scripts |
| `data/` | 25 runbooks, 227 postmortems, sample incidents, eval datasets and raw results |
| `frontend/` | Next.js app; forwards `/api/*` to the API, so the browser only talks to the frontend |
| `infra/terraform/`, `infra/server/` | AWS infrastructure, and the server's Compose stack with its deploy, backup and restore scripts |
| `tests/` | Unit and integration tests; the integration tests need a real Postgres with pgvector (`TEST_DATABASE_URL`) |
| `.github/workflows/` | `ci.yml` (tests and lint on every push and PR), `deploy.yml` (manual Deploy to AWS through OIDC) |
| `docs/` | Evaluation write-ups (`evaluation-phase2.md`, `-phase3.md`, `-remediation.md`, `-judges.md`), `deploy-aws.md`, ADRs in `decisions/`, the architecture diagram (`architecture.py` → `architecture.png`) |

Earlier benchmarks and their scripts (`run_rca_eval.py`, `judge.py` and others)
are kept as history; see `docs/evaluation.md`.

## Pipeline
```
POST /incidents/analyze (the browser calls /api/incidents/analyze)
  → the API saves the incident and a job in one transaction, returns 202
worker claims the job (SKIP LOCKED lease, renewed while it runs) → run_analysis():
  triage (gpt-4o-mini)
  → retrieval (BM25 + pgvector, RRF, Cohere rerank, adaptive cut)
  → rca (Claude Haiku 5.5; Neo4j dependency graph when configured)
  → remediation (gpt-4o-mini)
  progress is stored per step; GET /incidents/{id} polls it
```
LLM steps fall back gracefully when an API key is missing or a call fails.

## Decisions (evidence in docs/)
- Postgres holds records, the job queue and the vectors (pgvector). Redis and
  Qdrant were removed; pgvector returned the same rankings as Qdrant on 126 of
  126 dev queries.
- Models: gpt-4o-mini for triage and remediation (`MODEL_AGENTS`,
  `MODEL_REMEDIATION`), Claude Haiku 5.5 for RCA (`MODEL_RCA`), chosen by the
  Phase 2 comparison. gpt-4o for remediation was measured and not adopted.
- Retrieval settings come from the Phase 3 experiments. Change them only with
  a measurement on the dev split, and run the test split once.
- Every published metric comes from a committed raw result file.

## Environment
- Python 3.12 with uv (`.venv/` is not committed); Node for the frontend.
- `.env` is created from `.env.example` and never committed.
- Local: `docker compose up` runs Postgres with pgvector, Neo4j, the API, the
  worker and the frontend.
- Production: AWS, see `docs/deploy-aws.md`. One EC2 server behind
  CloudFront, defined in Terraform; secrets in Parameter Store; deploys from
  GitHub Actions (OIDC) or `scripts/aws/deploy.ps1`.
- Development is on Windows; the `scripts/aws` scripts run in Windows
  PowerShell 5.1.

## Key imports
```python
from rootcause.core.config import get_settings
from rootcause.api.app import create_app
from rootcause.agents import run_analysis
from rootcause.rag import get_retriever
from rootcause.jobs import queue
```
