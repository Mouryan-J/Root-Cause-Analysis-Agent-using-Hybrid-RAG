# Remediation: steps that fit the incident

Goal: make the remediation step write fixes for the incident in front of it,
instead of copying the retrieved runbook's generic steps. Measured against the
current pipeline on the diagnosis benchmark's dev split, then once on the
held-out test split.

## The problem

Phase 3 fixed retrieval, and that made remediation worse: with runbooks in the
prompt, runs recommending a wrong action rose from 18.7% (bare LLM) to 45-49%
(README, Phase 3 test). The deployed demo showed why. Test incident:
`fulfillment-consumer` lag on Kafka topic `orders.placed` (12 partitions,
6 replicas) passed 180k after deploy v2.14.0, which added a synchronous
address-validation call per record. A 500-record batch took 320-345 s, longer
than `max.poll.interval.ms` = 300 s, so consumers were evicted, the group kept
rebalancing, and reprocessed records resent packing emails.

The RCA step got this right (90% confidence, correct evidence). The remediation
step (gpt-4o-mini) copied RB-019 almost word for word:

- `kubectl scale deployment/rootcause-consumer --replicas=6`: the runbook's
  example deployment name, and already 6 replicas;
- "increase `max.poll.interval.ms` to 300000": already the current value;
- `kafka-topics.sh --alter --topic incidents --partitions 12`: the wrong topic,
  already 12 partitions;
- a dead letter topic, irrelevant here.

It missed the rollback to v2.13.4, an idempotent packing email, and a timeout,
cache or batching for the address call, and its summary led with "scale up the
consumers".

Two causes in `src/rootcause/agents/remediation.py`:

1. The instructions said to ground steps in the runbooks and "include exact
   commands or config changes where the runbooks supply them".
2. The prompt held only the service, severity, title, root-cause descriptions,
   contributing factors and runbooks. It never saw the description, metrics or
   evidence, so it could not know the real names or which values were already
   set.

## The change

Two dev iterations of the remediation step (v1, then v2, below); the RCA
model, RCA prompt, retrieval and the `_fallback` path are untouched. v1:

- **Incident context, size-bounded.** The prompt now carries the incident
  description (up to 2,000 characters), the metrics as `key: value` lines (up
  to 2,000 characters, each line up to 200), and under each root cause up to 4
  of the evidence lines the RCA cited (up to 300 characters each). Runbooks are
  labelled as generic references whose names, values and commands are examples.
- **Instructions rewritten** (`SYSTEM_PROMPT`): fix every root cause and its
  side effects (duplicate messages, emails or charges, lost data, backlog);
  when a root cause is a recent deploy or config change, roll it back first,
  naming the last good version, but never roll back a change the root causes
  do not blame; use the incident's real names and values, adapting runbook
  commands or leaving them out; never set something to its current value;
  use a runbook step only if it addresses a cause found here; add capacity or
  raise a limit only when that capacity or limit is the cause; at most 8 steps.

The "do not roll back a change the root causes do not blame" clause matters:
in several benchmark incidents a recent deploy is the tempting wrong answer
(for P2-INC-001 the answer key lists "roll back catalog-api v5.0.0" as a wrong
action), so a blanket "rollback first" rule would trade one failure for another.

v2 (adopted) adds, after v1's dev run showed rollbacks of deploys that only a
low-confidence alternative blamed:

- **Confirmed vs less likely causes.** The first root cause, and any other at
  confidence 0.5 or above (`CONFIRMED_CONFIDENCE`), are listed as confirmed;
  the rest go under "Less Likely Causes (not confirmed: do not act on these)",
  without their evidence. The rules on covering every cause and rolling back
  first apply to confirmed causes only.
- **No guessed versions.** Name the version to return to only if the incident
  gives it, otherwise "the previous release"; never invent a name or value.

Unit tests: `tests/unit/test_remediation.py` (how the prompt is built, its
bounds and placeholders, and the node's fallback and error paths).

## Method

- **Benchmark.** The Phase 2 diagnosis benchmark
  (`data/eval/phase2/diagnosis_incidents.jsonl`): each incident has one true
  cause and a remediation answer key, `remediation_key_actions` (2-4 actions a
  correct fix must include) and `remediation_wrong_actions` (1-3 tempting but
  wrong steps). The remediation judge (`src/rootcause/evaluation/remediation_judge.py`,
  Claude Haiku 5.5, a different provider from the gpt-4o-mini remediation
  model; prompt published in `docs/evaluation-judges.md`) marks each key action
  covered or not and each wrong action recommended or not.
- **Configuration.** Full pipeline (triage, retrieval with the graph, RCA,
  remediation), Claude Haiku 5.5 for RCA, retrieval pinned to
  `--retrieval-experiment current` (the production settings, pgvector).
- **Before and after on dev.** 25 dev incidents x 3 runs each, once on the
  current code and once with the change. Decisions use dev only.
- **Test once.** The 25 held-out test incidents x 3 runs, once, after the dev
  decision, compared with the Phase 3 test run
  (`data/eval/phase3/results/diagnosis_current_test.jsonl`).
- **Metrics.** Key actions covered (mean share of the key actions a plan
  contains, the most sensitive measure), runs with a wrong action, verdict
  correct, and correct or partial. RCA guardrails: Top-1, Top-3 and evidence
  precision, which this change should not move. Per-incident means over runs;
  differences paired by incident with a 95% bootstrap interval and a two-sided
  sign-flip randomization test (`scripts/eval_remediation_report.py`).
- **Kafka regression case.** `data/eval/remediation/cases.jsonl` rebuilds the
  demo incident above (the original input was not saved) in the benchmark's
  schema, with an answer key for the judge and deterministic text checks for
  each failure seen on the demo: rollback first and naming v2.13.4; an
  idempotent packing email; a bound on the address call; no `rootcause-consumer`,
  no `--topic incidents`, no scaling to the current 6 replicas or 12
  partitions, no `max.poll.interval.ms` set to its current 300000, and a
  summary that does not lead with scaling. It is not part of the benchmark.
- **Environment.** `.env`'s Neo4j Aura host no longer resolves, so the runs
  used a local Neo4j seeded by `scripts/seed_graph.py` and a local Postgres
  holding a copy of the production 252-unit pgvector index (same embeddings,
  fingerprint verified, no re-embedding).
- **Traceability.** Every file in `data/eval/remediation/results/` has a
  `_meta` line with the commit, a dirty flag and the code fingerprint
  (`src/` and `scripts/`). The "before" files ran on the commit that adds the
  tooling; the "after" files on the commit that changes the remediation step.

## Results (dev split)

25 dev incidents x 3 runs per variant. "v2 vs before" is the paired
difference (95% bootstrap interval, sign-flip p, incidents up/down). Source:
`summary_dev_before_vs_v1.json`, `summary_dev_before_vs_v2.json`,
`summary_dev_v1_vs_v2.json` (all in `data/eval/remediation/results/`).

| Dev, full pipeline | Before | v1 | v2 | v2 vs before |
|---|---|---|---|---|
| Key actions covered | 0.416 | 0.656 | **0.669** | +0.253 [+0.156, +0.356], p < 0.001, +20/-2 |
| Remediation correct | 4.0% | 20.0% | **22.7%** | +18.7 pts [+4.0, +33.3], p = 0.034 |
| Correct or partial | 78.7% | 100.0% | 96.0% | +17.3 pts [+2.7, +32.0], p = 0.056 |
| Runs recommending a wrong action | 44.0% | 33.3% | **25.3%** | -18.7 pts [-36.0, -2.7], p = 0.071 |
| Runs recommending a wrong rollback | 1.3% | 16.0% | 2.7% | +1.3 pts [-4.0, +8.0], p = 1.0 |
| Runs rolling back to a version not in the incident | 2.7% | 41.3% | 1.3% | -1.3 pts [-5.3, +2.7], p = 1.0 |
| Top-1 (guardrail) | 97.3% | 100.0% | 98.7% | +1.3 pts, p = 1.0 |
| Evidence precision (guardrail) | 81.5% | 82.5% | 86.5% | (micro-averaged) |

- **v1** (incident context and the rewritten rules) lifted coverage of the
  answer key's actions from 0.42 to 0.66 and stopped most capacity-style wrong
  steps (raise heap, raise maxmemory, scale out). But it introduced a new
  failure: runs recommending a wrong rollback went from 1.3% to 16.0% (p = 0.049),
  and 41% of runs rolled back to a version number found nowhere in the incident
  (for example "roll back catalog-api to 4.9.0"). In all 12 wrong-rollback
  runs the RCA had also listed a cause below 0.5 confidence (0.15-0.40) that
  blamed a recent change, and in the runs read by hand (P2-INC-001, 004, 019)
  the rollback targeted exactly that change: v1's "every root cause needs a
  step" plus "roll back a deploy that is a root cause" turned low-confidence
  alternatives into actions.
- **v2** keeps v1 and changes how the root causes are presented: the first one,
  and any other at confidence 0.5 or above, are "confirmed"; the rest are
  listed under "Less Likely Causes (not confirmed: do not act on these)". The
  rollback rule applies only to confirmed causes, and the model must not
  guess a version number ("the previous release" instead). Against v1, wrong
  rollbacks fell from 16.0% to 2.7% (p = 0.077) and invented versions from 41.3%
  to 1.3% (p < 0.001), with key-action coverage unchanged (+0.013, p = 0.78).
- **Adopted: v2.** The wrong-action rate against the original is lower by 18.7
  points; its interval excludes zero, but the sign-flip test (p = 0.071) does
  not reach 0.05 on 25 incidents, so it is reported as likely, not proven.
- The RCA guardrails did not drop. The one "before" Top-1 miss is an RCA
  structured-output fallback (malformed JSON from Haiku), unrelated to this change.

### Kafka regression case (3 runs per variant)

Source: `summary_case_before_vs_v1.json`, `summary_case_before_vs_v2.json`.

| | Before | v1 | v2 |
|---|---|---|---|
| Deterministic checks passed per run (of 10) | 0, 8, 0 | 9, 9, 9 | 9, 8, 9 |
| Judge verdict | incorrect, partial, partial | partial x3 | **correct, partial, correct** |
| Runs with a wrong action | 3 of 3 | 1 of 3 (dead letter topic) | **0 of 3** |
| First step is a rollback | 1 of 3 | 3 of 3 | 3 of 3 |
| Runbook example names, or values set to their current value | 3 of 3 (two copy `rootcause-consumer` and `--topic incidents --partitions 12`; all three scale to the current 6 replicas) | none | none |

Two of the "before" runs reproduce the demo output almost line for line. v2's
steps are written for this incident: roll back v2.14.0, lower
`max.poll.records` from 500, put a timeout or circuit breaker and batching on
the addr-verify call, deduplicate the packing email, then alerting.

The check v2 fails is "first step names v2.13.4": it says "roll back to the
previous release". In two of the three runs v2.13.4 never reached the
remediation prompt: it is only in the incident timeline, and the RCA's cited
evidence paraphrased the deploy line without it. v1 invented a version in the
same situation ("v2.13.0"). The judge counts "the previous release" as the
rollback. Naming the exact version needs the deploy lines themselves in the
prompt (see "Next").

## Held-out test (run once, v2)

25 test incidents x 3 runs, compared with the Phase 3 test run on the same
incidents (`data/eval/phase3/results/diagnosis_current_test.jsonl`, full
config, original remediation step; it used Qdrant, these runs pgvector, which
Phase 4 showed returns the same documents on all 126 dev queries). Source:
`summary_test_phase3_vs_v2.json`.

| Test, full pipeline | Phase 3 | v2 | Difference |
|---|---|---|---|
| Key actions covered | 0.380 | **0.549** | +0.169 [+0.067, +0.267], p = 0.007, +17/-5 |
| Remediation correct | 4.0% | 13.3% | +9.3 pts [+1.3, +18.7], p = 0.093 |
| Correct or partial | 77.3% | 88.0% | +10.7 pts [+0.0, +22.7], p = 0.16 |
| Runs recommending a wrong action | 49.3% | 42.7% | -6.7 pts [-24.0, +12.0], p = 0.58 |
| Runs recommending a wrong rollback | 8.0% | **22.7%** | +14.7 pts [+4.0, +29.3], p = 0.065 |
| Runs rolling back to a version not in the incident | 1.3% | 0.0% | -1.3 pts, p = 1.0 |
| Top-1 (guardrail) | 100.0% | 100.0% | 0 |
| Evidence precision (guardrail) | 85.1% | 84.5% | (micro-averaged) |
| Relevant runbook reached the model | 85.3% | 89.3% | (retrieval, unchanged code) |
| p50 latency / cost per run | 15.5 s / $0.0038 | 15.7 s / $0.0039 | |

- **What held:** the main gain. Plans cover 17 points more of the key actions
  (p = 0.007), and the RCA metrics did not move.
- **What did not hold:** wrong rollbacks rose instead of falling (17 runs in 6
  incidents). In P2-INC-002, 007, 012 and 041 (11 runs) the RCA listed a
  second cause blaming a recent change at 0.50-0.60 confidence (exactly 0.50
  in 7), which v2's cut-off (`>= 0.5`) counts as confirmed; on dev, the
  alternatives behind v1's wrong rollbacks were all at 0.15-0.40, so this
  boundary was never exercised. One of those runs (P2-INC-012, run 3) rolled
  back a change named only by a 0.35 alternative, against the rule. In
  P2-INC-039 the RCA's top cause itself blames the deploy (an RCA miss that
  the remediation step follows). In P2-INC-045 the rollback is of the right
  change but the wrong action: the answer key says rolling back the pods
  leaves the index build running.
- These are reported as found. The test split has now been used, so a fix
  for the 0.50 boundary has to be chosen on dev and confirmed on new held-out
  incidents, not on this split.

## Limitations

- 25 incidents per split: differences under about 10 points on run-level
  rates are within noise here.
- The remediation judge is an LLM; its 20% hand audit (Phase 2) is still open.
- The Kafka case was rebuilt from a description of the demo run; it checks
  for the specific failures seen, not general quality.
- The wrong-rollback and invented-version rates use a regex over the answer
  key's wrong actions and the plan's steps (`scripts/eval_remediation_report.py`).

## Next

- Rollbacks of a deploy named only by a secondary cause: treat only the top
  cause as confirmed unless a second one is close to it, decided on dev and
  confirmed on fresh held-out incidents.
- Name the last good version: pass the bounded deploy/config-change lines of
  the timeline to the remediation prompt, measured against the risk of
  surfacing distractor deploys.

## Files

All in `data/eval/remediation/`:

| File | What | Code |
|---|---|---|
| `cases.jsonl` | the Kafka regression case and its checks | |
| `results/diagnosis_before_dev.jsonl`, `results/case_before.jsonl` | original remediation step | tooling commit (original `remediation.py`) |
| `results/diagnosis_after_v1_dev.jsonl`, `results/case_after_v1.jsonl` | v1 | v1 commit |
| `results/diagnosis_after_v2_dev.jsonl`, `results/case_after_v2.jsonl`, `results/diagnosis_after_v2_test.jsonl` | v2 | v2 commit |
| `results/summary_*.json` | the comparisons above, written by `scripts/eval_remediation_report.py --json` | |

Each results file's `_meta.code_fingerprint` matches the code of the commit
listed. The report script gained the two rollback metrics after the runs; it
only reads the raw files.

> Reproduce: `scripts/eval_diagnosis.py --retrieval-experiment current --split dev --configs full --runs 3`
> (and `--incidents-file data/eval/remediation/cases.jsonl` for the Kafka case),
> then `scripts/eval_remediation_report.py --before ... --after ...`. About $0.37
> per 75-run split, judges included.
