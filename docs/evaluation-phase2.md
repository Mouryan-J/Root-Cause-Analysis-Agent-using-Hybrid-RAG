# Phase 2 evaluation: baseline

This is the baseline for the restart plan. Later phases are compared against
it on the **held-out test split only**. Every number here comes from the raw
files in `data/eval/phase2/results/`, produced by the scripts named below;
[`REPORT.md`](../data/eval/phase2/results/REPORT.md) has every table for both
splits. The earlier benchmarks in [`evaluation.md`](evaluation.md) are kept as
history.

## Results (held-out test split)

### Retrieval: 94 queries

| Config | Recall@1 | Recall@3 | MRR | p50 latency |
|---|---|---|---|---|
| `bm25` | 39.4% | 45.7% | 0.447 | 1 ms |
| `bm25_rerank` | 17.0% | 17.0% | 0.170 | 558 ms |
| `hybrid` (BM25 + Qdrant, RRF) | **50.0%** | **62.8%** | **0.584** | 652 ms |
| `hybrid_rerank` (production) | 18.1% | 18.1% | 0.181 | 1559 ms |

**The production reranker makes retrieval worse.** On 75 of the 94 test
queries (171 of all 220) Cohere scores every candidate below
`MIN_RERANK_SCORE` (0.05), so retrieval returns nothing. In 43 of those 75,
`hybrid` had an expected runbook in its top 3 before reranking. Recall@1 equals
Recall@3 for the rerank configs because they rarely return more than one
document. No rerank or vector call failed in this run.

### Diagnosis: 25 incidents x 3 runs per configuration

Top-1 shows the mean and the 95% bootstrap interval over incidents. Cost per
run is the system under test only (judges excluded).

**Claude Haiku 4.5** (`claude-haiku-4-5-20251001`, the RCA model during Phase 2; replaced by Haiku 5.5 afterwards)

| Config | Top-1 | Top-3 | Evidence precision | Remediation correct | Correct or partial | Relevant runbook retrieved | Consistency | p50 latency | Cost per run |
|---|---|---|---|---|---|---|---|---|---|
| `bare_llm` | 100.0% [100-100] | 100.0% | 80.9% | 0.0% | 78.7% | n/a | 100.0% | 18.9 s | $0.0094 |
| `retrieval_only` | 100.0% [100-100] | 100.0% | 84.4% | 2.7% | 61.3% | 61.3% | 100.0% | 21.3 s | $0.0113 |
| `full` | 96.0% [92-100] | 96.0% | 87.7% | 4.0% | 60.0% | 61.3% | 88.0% | 21.2 s | $0.0113 |

**Claude Haiku 5.5** (`claude-haiku-5-5`)

| Config | Top-1 | Top-3 | Evidence precision | Remediation correct | Correct or partial | Relevant runbook retrieved | Consistency | p50 latency | Cost per run |
|---|---|---|---|---|---|---|---|---|---|
| `bare_llm` | 100.0% [100-100] | 100.0% | 86.2% | 4.0% | 85.3% | n/a | 100.0% | 10.1 s | $0.0010 |
| `retrieval_only` | 97.3% [92-100] | 100.0% | 86.5% | 4.0% | 78.7% | 54.7% | 96.0% | 13.4 s | $0.0034 |
| `full` | 100.0% [100-100] | 100.0% | 86.2% | 4.0% | 82.7% | 58.7% | 100.0% | 13.6 s | $0.0034 |

### What the baseline shows

- **Top-1 is at its ceiling, so it cannot show what retrieval or the graph
  add.** The bare LLM names the true cause in every test run on both models,
  including all 24 runs of the 8 incidents built to need the dependency graph.
  The incidents' logs carry enough of the mechanism for the model to name it,
  and the model never proposes the non-dependency that only the graph rules
  out. Later phases should be judged on retrieval, remediation and evidence
  precision, not Top-1.
- **Retrieval currently hurts remediation.** With Haiku 4.5, correct-or-partial
  remediation falls from 78.7% (bare LLM) to 61.3% once retrieved documents are
  added; with Haiku 5.5, from 85.3% to 78.7%. The relevant runbook reached the
  model in only 55-61% of runs.
- **Strictly correct remediation is rare** (0-4% on test): plans usually miss
  at least one key action or include one of the wrong actions. The judge
  hand-check will show whether the judge is too strict.
- **More context raises evidence precision with Haiku 4.5** (80.9% bare,
  84.4% with documents, 87.7% with the graph). With Haiku 5.5 it is flat
  (86.2-86.5%).
- **Haiku 5.5 matches or beats Haiku 4.5** on the production `full`
  configuration: Top-1 100.0% vs 96.0% (intervals overlap), correct-or-partial
  remediation 82.7% vs 60.0%, consistency 100% vs 88%, evidence precision
  86.2% vs 87.7%, at 30% of the cost per run ($0.0034 vs $0.0113) and 36% lower
  median latency (13.6 s vs 21.2 s).

### Judge hand-check

A seeded 20% of judge decisions (180 root-cause and 180 remediation verdicts)
is in `data/eval/phase2/review/judge_review_sample.csv`, waiting for a human
verdict on each row. Agreement will be reported here once it is filled in
(`scripts/eval_review_sheet.py agree`).

### Spend

Estimated from recorded token usage and Cohere calls at list prices: Haiku 4.5
runs $4.78 plus $0.43 for judges; Haiku 5.5 runs $1.18 plus $0.42 for judges;
about $6.81 in total. The estimates price every Cohere call at production
rates, although the calls made on the Trial key were free.

## What is measured

| Question | Benchmark | Script |
|---|---|---|
| Does retrieval find the right runbook? | 220 search queries over 25 runbooks + 227 postmortems | `scripts/eval_retrieval.py` |
| Does the system name the true root cause, cite real evidence and propose the right fix? | 50 incidents × 3 configurations × 3 runs | `scripts/eval_diagnosis.py` |
| Does Claude Haiku 5.5 do as well as Haiku 4.5 (current) at a lower price? | the same 50 incidents on each model | `scripts/eval_diagnosis.py --model` |

`scripts/eval_report.py` turns the raw files into `summary.json` and `REPORT.md`.

## Datasets

Both live in `data/eval/phase2/` and were built by
`scripts/eval_build_datasets.py`, which validates every record and assigns the
split.

**Retrieval queries** (`retrieval_queries.jsonl`, 220). Written to be realistic
and hard rather than to echo the runbooks: pasted log lines and stack traces,
alert text, Slack-style reports, terse searches and long multi-symptom ones.

- Difficulty: 20% easy (may use the runbook's own terms), 35% medium (at most
  one distinctive term), 45% hard (none of the runbook's distinctive terms or
  exact error strings).
- 8-10 queries per runbook; 22 queries accept two runbooks.
- The old 50-query set reused each runbook's wording, which is why it scored 96%.

**Diagnosis incidents** (`diagnosis_incidents.jsonl`, 50). Two per runbook. The
system sees only the alert title, a symptom-only description, a timeline, log
lines and a metrics snapshot. Each incident also carries, hidden from the
system:

- 3-4 candidate causes: exactly one correct, the others tempting because they
  share real evidence with the incident (a deploy touching the same component,
  a genuine but secondary anomaly), each with the evidence that rules it out;
- the true remediation, 2-4 **key actions** a correct fix must include and
  1-3 **wrong actions** (usually acting on a tempting wrong cause);
- tier: 1 = one inference, 2 = must rule out a distractor using evidence
  direction, 3 = multi-hop;
- `requires_graph` (16 incidents): the root cause is in a direct dependency of
  the service that the logs name only by its type ("a downstream internal
  call"), and one wrong candidate names a dependency the service does not
  have, so only the dependency graph rules it out. Their topology is checked
  against `scripts/seed_graph.py`.

**Held-out split.** Queries: about 40% test (94), balanced per runbook and
difficulty. Incidents: 25 test, one of each runbook's pair, with the harder
incident of each pair alternating between dev and test so both splits hold 8
graph incidents and 8 tier-3 incidents. Splits are stored in each record and
never reassigned. Tune on `dev`; report `test`.

## Configurations compared

All three call the same production node functions (same prompts, parsing and
grounding filter). Only the context differs.

| Config | Steps | Context the RCA model gets |
|---|---|---|
| `bare_llm` | RCA, remediation | incident only |
| `retrieval_only` | triage, retrieval, RCA, remediation | incident + retrieved docs |
| `full` (production) | triage, retrieval, RCA, remediation | incident + retrieved docs + dependency graph |

Retrieval configurations: `bm25`, `bm25_rerank`, `hybrid` (BM25 + Qdrant
vectors fused with RRF) and `hybrid_rerank` (production: retrieve 12, rerank to 6).

## Metrics

| Metric | Definition |
|---|---|
| Recall@1, Recall@3 | share of queries with an expected doc in the top 1 / 3 |
| MRR | mean reciprocal rank of the first expected doc (rerank configs return at most 6, so MRR@6) |
| Top-1, Top-3 accuracy | the first / any of the first three delivered hypotheses matches the true cause, per the root-cause judge. Strict: an error or fallback counts as wrong |
| Evidence precision | share of the top hypothesis's cited evidence that matches real input (incident fields, logs, metrics, graph, retrieved docs), measured **before** the grounding filter removes ungrounded evidence |
| Remediation correctness | remediation judge: correct (all key actions, no wrong action), partial, incorrect (no key action) |
| Relevant runbook retrieved | share of runs whose retrieved docs include one of the incident's relevant runbooks |
| Consistency | share of incidents whose 3 runs agree on top-1 correctness |
| Latency | wall-clock per run, all steps (p50, p90) |
| Cost | list-price estimate from recorded token usage plus Cohere calls (`src/rootcause/evaluation/pricing.py`); judge cost is reported separately |

Accuracy intervals are 95% bootstrap intervals over incidents (each incident's
mean over its runs), since runs of one incident are not independent.

## Judges

See [`evaluation-judges.md`](evaluation-judges.md): gpt-4o-mini judges the
Claude RCA output; Claude Haiku 5.5 judges the gpt-4o-mini remediation. A
seeded 20% of decisions goes into `data/eval/phase2/review/judge_review_sample.csv`
for a human check (`scripts/eval_review_sheet.py`).

## Environment for the recorded run

- Neo4j: local container seeded by `scripts/seed_graph.py` (the Aura instance
  no longer exists).
- Qdrant: local `qdrant/qdrant:v1.12.0`, the image `docker-compose.yml` uses.
  The client is 1.18 and warns about the version gap; queries worked, with
  failures counted.
- Cohere: the retrieval benchmark, all Haiku 4.5 runs and the first 101
  Haiku 5.5 runs used a Trial key (40 calls a minute, 1,000 a month). The eval
  scripts rate-limit and retry on 429 (`src/rootcause/evaluation/cohere_limit.py`).
  The monthly cap was reached during the Haiku 5.5 run; the run was stopped,
  the one run whose rerank had failed was deleted, and the remaining 235 runs
  used a production key with the same models. The retrieval file records zero
  vector and rerank failures, and no kept diagnosis run has a failed rerank
  (`rerank_suspect_failed`). Diagnosis files do not record vector failures per
  run; the run logs reported none.
- All five run segments (retrieval, Haiku 4.5, three Haiku 5.5 segments)
  carry the same code fingerprint (`580d8613...`), so they ran identical code.

## Known limits

- Incidents, candidate causes and queries were drafted with Claude (Opus) and
  checked by script and by spot reading. Claude Haiku is the model under test,
  and a shared model family can share blind spots.
- The `requires_graph` incidents did not end up needing the graph. Some carry
  product-flavoured errors ("too many clients already") that give the
  dependency type away, and the wrong candidate that only the graph rules out
  was never proposed by the model. A harder set would need logs that leave two
  real dependencies equally plausible. It must be built and split before any
  run, not tuned against these test results.
- 25 test incidents is small. Read differences of a few points as noise unless
  the intervals separate.
