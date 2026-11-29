# Phase 3: retrieval improvements

Goal: improve retrieval measured against the [Phase 2 baseline](evaluation-phase2.md),
changing one thing at a time.

## Method

- **One change per experiment.** Each experiment in `EXPERIMENTS`
  (`scripts/eval_retrieval.py`) flips one `HybridRetriever` setting from the
  current production default and records which setting it changed. A change
  that wins is adopted as the new production default, and the next experiment
  is measured against it.
- **Decide on dev, report on test.** Every decision uses the 126 dev queries.
  The 94 held-out test queries are run once, at the end, on the adopted
  configuration, and compared with the Phase 2 baseline. The diagnosis
  benchmark is then rerun on its test split with the adopted retriever.
- **Traceability.** The dev experiments ran while the code was growing (each
  experiment added a setting), so their files carry earlier code
  fingerprints; every file's `_meta` records the exact retriever settings it
  ran with. The two held-out test files (`retrieval_current_test.jsonl`,
  `diagnosis_current_test.jsonl`) carry the fingerprint of the commit that
  adds them.
- **Raw results for every number.** Each run writes
  `data/eval/phase3/results/retrieval_<experiment>_<split>.jsonl` plus a
  summary, stamped with the code fingerprint. Rerank runs record every
  reranked score, so the score floor (`MIN_RERANK_SCORE`) can be chosen from
  the same run without extra calls.

## Experiment queue

| # | Experiment | The one change | Status |
|---|---|---|---|
| 1 | `rerank_full_doc` | the reranker sees the whole document instead of its first 512 characters (mostly title and metadata) | adopted |
| 2 | `rerank_no_floor` | `MIN_RERANK_SCORE` 0.05 -> 0.0, chosen from the floor sweep recorded in experiment 1 | adopted (to be confirmed on diagnosis) |
| 3 | `bm25_words` | strip punctuation and split identifiers (`snake_case`, `camelCase`, `OOMKilled`, dotted and slashed names) instead of splitting on spaces only | adopted |
| 4 | `sections` | index each `##` section as its own unit for BM25 and vectors; a document scores as its best section | not adopted (gain within noise) |
| 5 | `runbook_quota` | reserve 8 of the 12 reranker candidates and 4 of the 6 delivered docs for runbooks, delivered first; postmortems fill the rest | superseded by 7 (same diagnosis quality, more documents) |
| 6 | `pool30` | the reranker scores 30 fused candidates instead of 12 | not adopted (no gain) |
| 7 | `quota_adaptive` | experiment 5 plus the adaptive cut (precision stage, below) | **adopted** after the dev diagnosis check |
| - | pgvector | move the vectors from Qdrant to Postgres + pgvector; expected to keep quality and remove a service | waiting for a decision (now or in Phase 4) |
| - | fuller postmortems | needs a decision first (see below) | open |

**Fuller postmortems.** The 227 postmortems are one-paragraph summaries
(median 487 characters) of public write-ups by other companies. Copying the
full original text into this repository raises copyright questions, so a
fuller version would have to be our own longer summaries. The retrieval
benchmark's expected documents are all runbooks, so this change can only be
measured on the diagnosis benchmark.

## Results (dev split, 126 queries)

Each row adds one change to the row above. "Production" is the full pipeline
(BM25 + vectors, fused, reranked from 12 to 6); "empty" counts queries for
which it returned no documents.

| Step | Results file | BM25 R@1 | Hybrid R@1 | Production R@1 | Production R@3 | Production MRR | Empty |
|---|---|---|---|---|---|---|---|
| Phase 2 production | `retrieval_baseline_dev.jsonl` (BM25 and hybrid: Phase 2 `retrieval_raw.jsonl`) | 38.1% | 47.6% | 23.8% | 23.8% | 0.238 | 96 |
| 1. whole-document rerank | `retrieval_rerank_full_doc_dev.jsonl` | (unchanged) | (unchanged) | 42.1% | 43.7% | 0.429 | 70 |
| 2. no score floor | `retrieval_rerank_no_floor_dev.jsonl` | 38.1% | 47.6% | 62.7% | 69.1% | 0.668 | 0 |
| 3. words tokenizer | `retrieval_bm25_words_dev.jsonl` | **58.7%** | 61.9% | 64.3% | 71.4% | 0.686 | 0 |
| 4. section index (not adopted) | `retrieval_sections_dev.jsonl` | 56.4% | 62.7% | 66.7% | 73.8% | 0.709 | 0 |
| 5. runbook quota (vs 3) | `retrieval_runbook_quota_dev.jsonl` | | | 81.7% | 92.1% | 0.869 | 0 |
| 6. pool of 30 (vs 3, not adopted) | `retrieval_pool30_dev.jsonl` | | | 65.9% | 73.8% | 0.696 | 0 |
| 7. quota + adaptive cut (vs 3) | `retrieval_quota_adaptive_dev.jsonl` | | | 81.8% | 92.1% | 0.865 | 0 |

**Recall against precision** for the production pipeline (dev). "Recall" is a
labelled runbook anywhere in what the LLM receives; "wrong runbooks" counts
delivered runbooks that are not the labelled answer, the distractor type most
likely to mislead the LLM.

| Setup | Docs sent to the LLM | Recall | Recall, hard queries | Wrong runbooks per query | Postmortems per query |
|---|---|---|---|---|---|
| 3. current production | 6.00 | 76.2% | 54.5% | 1.44 | 3.73 |
| 5. runbook quota | 6.00 | 93.7% | 89.1% | 2.97 | 2.00 |
| 7. quota + adaptive cut | 2.23 | 92.1% | 85.5% | 1.21 | 0.01 |

Paired against experiment 3 (randomization test, 10,000 sign flips; 95%
bootstrap interval of the difference): the quota gains 22 queries and loses
none on Recall@1 (+17.5 points, [+11.1, +24.6], p = 0.0001) and on Recall@6
(+17.5, [+11.1, +24.6], p = 0.0001). The pool of 30 does not separate from
experiment 3 (Recall@1 +1.6 [-1.6, +5.6], p = 0.69).

**Query by query.** Each change compared with the row above it on the same
126 queries: queries it newly gets right / newly gets wrong, and a two-sided
sign test on those changed queries.

| Change | Config | Recall@1 gained / lost | p | Recall@3 gained / lost | p |
|---|---|---|---|---|---|
| 1. whole-document rerank (vs Phase 2 production) | production | +26 / -3 | <0.01 | +27 / -2 | <0.01 |
| 2. no floor (vs 1) | production | +26 / -0 | <0.01 | +32 / -0 | <0.01 |
| 3. words tokenizer (vs 2) | BM25 | +29 / -3 | <0.01 | +30 / -2 | <0.01 |
| | hybrid | +20 / -2 | <0.01 | +12 / -1 | <0.01 |
| | production | +3 / -1 | 0.62 | +4 / -1 | 0.38 |
| 4. section index (vs 3) | BM25 | +8 / -11 | 0.65 | +4 / -9 | 0.27 |
| | hybrid | +10 / -9 | 1.00 | +9 / -6 | 0.61 |
| | production | +4 / -1 | 0.38 | +5 / -2 | 0.45 |
- **Experiment 1.** Even with the whole document, Cohere gives most of these
  queries low absolute scores, so the 0.05 floor still emptied 70 of 126
  result lists.
- **Experiment 2.** The floor sweep in experiment 1's file shows recall falls
  as soon as any floor is applied (Recall@1 62.7% at 0.0, 46.8% at 0.005,
  42.1% at 0.05). With no floor, the RCA model always receives 6 documents.
  The floor was meant to keep irrelevant documents away from it, so the final
  diagnosis run on the adopted retriever checks that this does not cost
  diagnosis quality.
- **Experiment 3.** Splitting identifiers and dropping punctuation lifts BM25
  by 20.6 points, and hybrid by 14.3. The production gain is smaller
  (+1.6 Recall@1, +2.3 Recall@3) because the reranker already recovers much of
  what BM25 missed.
- **Experiment 3 is adopted** for the BM25 and hybrid gains, which are large
  and clear; those paths serve every query when Cohere is unavailable. On the
  full production pipeline its gain is small and not significant on its own,
  with no net loss.
- **Experiment 4 is not adopted.** On production it gains 4 queries and loses
  1 (p = 0.38), BM25 alone gets worse, and it needs a second, 604-unit vector
  index. The option stays in the code (`index_unit = "section"`) with the
  document index as the default.
- The rerun of the experiment-2 settings inside experiment 3's comparison
  reproduced experiment 1's floor-0 figures exactly (62.7% / 69.1%), so these
  runs are repeatable.
- Production latency is about 1.0-1.1 s per query (p50), almost all of it
  the Cohere embed and rerank calls.

## Managing precision and recall

Retrieval now works in two stages, each with its own job and its own metric.

1. **Recall stage: get the right runbook in front of the reranker.** The
   runbook quota (experiment 5) puts the 8 best-fused runbooks and the 4
   best-fused postmortems into the 12 candidates, because in 36 of 45 earlier
   misses postmortems had pushed the right runbook out. Guardrail metric:
   **Recall@delivered** against the runbook labels.
2. **Precision stage: send the LLM only what is worth reading.** Cohere's
   scores rank well within a query (ROC-AUC 0.88 for labelled vs other
   delivered docs) but are not calibrated across queries (median top score
   0.013; 39 of 105 labelled docs score below 0.01), which is why the fixed
   0.05 floor failed. Cohere's own guidance is that scores are query-dependent
   and a threshold has to be calibrated. The adaptive cut is therefore
   relative to each query's top score: if the top doc scores at least 0.1,
   keep docs scoring at least 0.25 x top; otherwise keep the first 3. It is
   never empty. Every query with a top score of 0.1 or more had the right
   runbook in its top 6 (55 of 55). Metrics: **docs delivered** and
   **wrong runbooks delivered** (related-but-wrong documents mislead an LLM
   far more than unrelated ones).

**How the operating point is chosen** (industry practice: label-based
retrieval metrics correlate only weakly with RAG answer quality, so choose
by the downstream task):

- Candidates on dev: experiment 5 (always 6 docs) and experiment 7 (adaptive
  cut). Both run through the diagnosis benchmark's dev incidents; the winner
  is the one with better remediation and evidence precision, with Top-1 as a
  guardrail. The choice is then frozen and the test split is run once.
- **Graded relevance labels** replace "only runbooks are relevant" for
  precision metrics: the top results of every run are pooled per query and
  graded 0-3 by an LLM judge from a different model family than the one that
  wrote the queries, with a human audit of a stratified sample (agreement
  reported as Cohen's kappa). The existing runbook labels are fixed at the top
  grade. Headline metrics then become **nDCG@6** (graded, rank-aware),
  **Recall@6** (continuity with Phase 2), and **Precision@6 plus the
  distractor rate**, with Judged@6 reported so unjudged documents are visible.
- **Statistics:** every comparison is paired per query (randomization test
  and bootstrap interval). On 126 dev queries, differences under about
  8 points on hit/miss metrics are treated as unproven.

**Known caveats.** Runbook-first ordering raises runbook-label scores partly by
construction, which is why the graded labels and the diagnosis check decide,
not Recall alone. The adaptive cut drops almost all postmortems (0.01 per
query); a hand review of 25 dev queries found none of the dropped postmortems
directly relevant and about 1 in 6 useful context. The thresholds (0.1, 0.25,
3) were set on dev and are confirmed only by the test split.

Sources for the method: Cohere rerank best practices
(https://docs.cohere.com/docs/reranking-best-practices); BEIR
(https://ar5iv.labs.arxiv.org/html/2104.08663); LLM relevance labelling,
Thomas et al. (https://arxiv.org/html/2309.10621v3) and UMBRELA
(https://arxiv.org/html/2406.06519v1); TREC 2024 RAG automatic vs manual
assessment (https://arxiv.org/abs/2411.08275); "The Power of Noise"
(https://arxiv.org/html/2401.14887v4); eRAG
(https://arxiv.org/abs/2404.13781v1); RAGAS context precision
(https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/context_precision/).

## Dev diagnosis check (operating point)

Experiments 5 and 7 were run through the diagnosis benchmark's 25 dev
incidents x 3 runs (Claude Haiku 5.5, full pipeline;
`diagnosis_runbook_quota_dev.jsonl`, `diagnosis_quota_adaptive_dev.jsonl`).
The Phase 2 Haiku 5.5 dev runs (Phase 2 retrieval) are the reference.

| Dev, full pipeline | Phase 2 retrieval | 5. runbook quota | 7. quota + adaptive cut |
|---|---|---|---|
| Relevant runbook reached the model | 44.0% | **84.0%** | **84.0%** |
| Docs delivered per run | 0.48 | 6.00 | 2.08 |
| Top-1 | 98.7% | 100.0% | 97.3% |
| Remediation correct or partial | 82.7% | 78.7% | 78.7% |
| Key actions covered | 0.412 | 0.398 | 0.432 |
| Runs recommending a wrong action | 42.7% | 37.3% | 44.0% |
| Evidence precision | 85.2% | 83.9% | 83.9% |
| p50 latency / cost per run | 13.5 s / $0.0034 | 14.9 s / $0.0043 | 14.4 s / $0.0038 |

Paired per incident (randomization test, bootstrap 95% interval):

- Relevant runbook retrieved rises 40 points for both experiments
  ([+22.7, +56.0] for 5, [+22.7, +57.3] for 7, p < 0.001).
- No diagnosis metric separates. Experiment 7 vs 5: correct-or-partial +0.0
  [-10.7, +10.7], key actions covered +3.4 [-4.1, +11.0], wrong actions
  +6.7 [-2.7, +16.0]. Either experiment vs Phase 2 retrieval: every interval
  spans zero. With 25 incidents these intervals are wide (about +/-10 points).

**Decision: adopt experiment 7.** It gives the same diagnosis quality as
experiment 5 while sending a third of the documents, fewer wrong runbooks
(1.21 vs 2.97 per query on the retrieval benchmark) and costing less per run.
The production defaults are `RUNBOOK_QUOTA = (8, 4)` and
`CUTOFF = "adaptive"` in `src/rootcause/rag/retriever.py`.

**What the check also shows: retrieval is no longer the bottleneck.** Across
all 225 dev runs above, remediation is no better when the right runbook was
retrieved than when it was not (key actions covered 0.408 vs 0.428;
correct-or-partial 80.5% vs 78.8%). Within the 13 incidents that have runs of
both kinds, the gain is +0.036. The remediation step writes more steps when it
has a runbook (8.1 vs 6.2) but not more of the key actions. The next gain in
diagnosis quality therefore has to come from how the remediation step uses
the runbook, not from retrieving it more often.

## Graded relevance labels (designed, not yet run)

A labelling pass is designed and drafted (not yet in the repo): pool the top 6
of every retrieval run per query (3,642 query-document pairs, 242 of them
already labelled), grade each with gpt-4o-mini (a different model family from
the one that wrote the queries) at temperature 0 with a short reason, keep the
existing runbook labels at the top grade but also judge them blind as a
calibration check, and audit a seeded sample by hand (Cohen's kappa, with a
binary kappa of at least 0.6 required before a precision metric is
published). Estimated cost about $1. Two choices are open: the grade scale
(0-2 as drafted, or 0-3 as in TREC's UMBRELA) and the size of the human audit
(a 20% sample is about 650 rows; a stratified 150-200 is the common practice).
The test pool needs the frozen configuration's test run added before test
precision can be reported.

## Held-out test (final, run once on the frozen setup)

The adopted setup (`current` in `src/rootcause/evaluation/experiments.py`)
was frozen and run once on the test split
(`retrieval_current_test.jsonl`, `diagnosis_current_test.jsonl`), and is
compared with the Phase 2 test baseline from the same queries and incidents.
Paired per query (retrieval) or per incident (diagnosis); randomization test
and bootstrap 95% interval of the difference. No vector or rerank call failed.

### Retrieval: 94 held-out queries

| Config | Recall@1 | Recall@3 | MRR | Recall@1 difference |
|---|---|---|---|---|
| Production (Phase 2 -> Phase 3) | 18.1% -> **85.1%** | 18.1% -> **96.8%** | 0.181 -> **0.902** | +67.0 [+57.4, +76.6], p < 0.001 |
| BM25 only (fallback) | 39.4% -> 59.6% | 45.7% -> 69.1% | 0.447 -> 0.650 | +20.2 [+10.6, +29.8], p < 0.001 |
| Hybrid, no rerank | 50.0% -> 59.6% | 62.8% -> 72.3% | 0.584 -> 0.673 | +9.6 [+1.1, +19.1], p = 0.06 |

- Production returned no documents for 75 of 94 test queries in Phase 2 and
  for none now. It delivers 2.4 documents on average.
- Hard queries: production Recall@1 2.3% -> 75.0%, and the right runbook is
  among the delivered documents for 95.5% of them (was 2.3%).
- Wrong runbooks delivered: 1.31 per query (Phase 2 delivered almost nothing,
  0.02).

### Diagnosis: 25 held-out incidents x 3 runs (Claude Haiku 5.5)

| Full pipeline | Phase 2 | Phase 3 | Difference | Bare LLM (reference) |
|---|---|---|---|---|
| Relevant runbook reached the model | 58.7% | **85.3%** | +26.7 [+10.7, +44.0], p = 0.007 | n/a |
| Top-1 | 100.0% | 100.0% | 0 | 100.0% |
| Remediation correct or partial | 82.7% | 77.3% | -5.3 [-14.7, +2.7], p = 0.41 | 85.3% |
| Key actions covered | 0.404 | 0.380 | -0.024 [-0.080, +0.036], p = 0.48 | 0.457 |
| Runs recommending a wrong action | 45.3% | 49.3% | +4.0 [-4.0, +13.3], p = 0.58 | 18.7% |
| Evidence precision | 86.2% | 85.1% | | |
| p50 latency / cost per run | 13.6 s / $0.0034 | 15.5 s / $0.0038 | | |

The retrieval-only configuration shows the same pattern (relevant runbook
54.7% -> 84.0%, p = 0.008; correct-or-partial 78.7% -> 80.0%, p = 1.0).

### Conclusion

- **Retrieval: done.** On held-out queries the production retriever went
  from finding the right runbook first 18% of the time to 85%, and the right
  runbook now reaches the RCA model in 85% of held-out incident runs instead
  of 59%. Every change was decided on dev; the test split was used once.
- **Diagnosis quality did not change significantly.** Top-1 is at its
  ceiling with or without retrieval, and no remediation metric separates
  (25 incidents give intervals of about +/-10 points).
- **The remediation step is now the bottleneck.** With no retrieved
  documents at all, the bare LLM recommends a wrong action in 18.7% of runs;
  with retrieved documents, in 45-49%, before and after Phase 3. Runbook
  content pushes the remediation step toward the runbook's generic steps,
  some of which are wrong for the specific incident, and having the right
  runbook does not raise key-action coverage (see the dev check). The next
  improvement belongs in how remediation uses the runbook (for example,
  conditioning steps on the RCA's identified cause and flagging steps that
  contradict the evidence), measured on the same diagnosis benchmark.

## Phase 4: vectors moved to Postgres (pgvector)

The plan's last retrieval item, done with the same discipline: one change
(`vector_store` from `qdrant` to `pgvector`), measured on the 126 dev queries
against the Phase 3 setup run with identical code minutes earlier
(`retrieval_phase3_final_dev.jsonl` vs `retrieval_pgvector_dev.jsonl`).

| Dev | Recall@1 | Recall@3 | MRR | Identical ranked lists |
|---|---|---|---|---|
| Production, Qdrant | 81.8% | 92.1% | 0.865 | |
| Production, pgvector | 81.8% | 92.1% | 0.865 | 126 of 126 |
| Hybrid (no rerank), Qdrant | 61.9% | 73.8% | 0.679 | |
| Hybrid (no rerank), pgvector | 61.9% | 73.8% | 0.679 | 119 of 126 (same first result in all 126) |

The seven hybrid differences are reorderings below the top result (pgvector
searches exactly, Qdrant approximately) and change no metric. pgvector is now
the default (`VECTOR_STORE`), so the app needs one database for records, jobs
and vectors; Qdrant remains available as `VECTOR_STORE=qdrant`. The vector
index is rebuilt automatically when the corpus or the embedding settings
change (`src/rootcause/rag/vector_store.py`).
