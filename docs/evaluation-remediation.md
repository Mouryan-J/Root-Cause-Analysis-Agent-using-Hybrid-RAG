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

v2 (adopted until v3) adds, after v1's dev run showed rollbacks of deploys that only a
low-confidence alternative blamed:

- **Confirmed vs less likely causes.** The first root cause, and any other at
  confidence 0.5 or above (`CONFIRMED_CONFIDENCE`), are listed as confirmed;
  the rest go under "Less Likely Causes (not confirmed: do not act on these)",
  without their evidence. The rules on covering every cause and rolling back
  first apply to confirmed causes only.
- **No guessed versions.** Name the version to return to only if the incident
  gives it, otherwise "the previous release"; never invent a name or value.

v3 (adopted, current) adds, after v2's test run showed rollbacks of deploys
that a 0.50-0.60 secondary cause blamed:

- **Only the primary cause may call for a rollback.** The first root cause is
  marked "(primary)". A change that only another cause blames, even a
  confirmed one, is never rolled back or reverted; that cause gets a later,
  targeted step instead. Chosen on dev, confirmed on a new held-out set
  (below), because the test split had already been used.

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

## v3: rollback held-out set

The test split could not confirm a fix written in response to it, and dev
rarely shows the pattern (in 3 of 75 v2 dev runs a non-primary cause at 0.5 or
above blamed a change; 6 of 75 on test). So v3 was decided on dev and then
checked once on a new set built for this question.

- **The set.** `data/eval/remediation/heldout_rollback.jsonl`: 16 new incidents
  in the Phase 2 schema, drafted by a separate agent that did not see the
  remediation prompt or any result, then validated by `validate_incident`,
  read by hand and dry-run through the eval code with every API key blanked.
  New services; 13 tier 2, 2 tier 3, 1 tier 1. In 8 (`deploy_is_distractor`)
  a recent, plausible deploy or config change is ruled out by the evidence and
  rolling it back is a wrong action. In 8 (`deploy_is_cause`) the change is
  the cause and rolling it back is the first key action; two of these also
  carry a second, wrong change to roll back. The file's hash (`9c578480...`)
  is in every run's `_meta.incidents_sha256`, so the runs prove which version
  ran; it was frozen before either run.
- **Dev check first** (`summary_dev_v2_vs_v3.json`): against v2, wrong
  rollbacks 2.7% -> 0.0%, runs with a wrong action 25.3% -> 21.3%, key actions
  covered 0.669 -> 0.651 (-0.018, p = 0.65), Top-1 98.7% -> 100%: no
  regression. Against the original step, v3's dev runs with a wrong action
  fell from 44.0% to 21.3% (p = 0.010; `summary_dev_before_vs_v3.json`). Four
  v3 dev runs first hit the Anthropic account's usage limit; they were set
  aside (`diagnosis_after_v3_dev_discarded_usage_limit.jsonl`) and rerun on
  the same code once the limit was raised.
- **Held-out, v2 then v3, once each** (16 incidents x 3 runs;
  `summary_heldout_v2_vs_v3*.json`):

| Held-out | v2 | v3 | Difference [95% CI] |
|---|---|---|---|
| **All 16:** runs with a wrong rollback | 27.1% | **12.5%** | -14.6 pts [-29.2, -4.2] |
| All 16: remediation correct | 2.1% | 14.6% | +12.5 pts [+4.2, +22.9] |
| All 16: correct or partial | 87.5% | 93.8% | +6.2 pts [-2.1, +14.6] |
| All 16: key actions covered | 0.496 | 0.568 | +0.071 [-0.005, +0.163] |
| All 16: runs with a wrong action | 33.3% | 25.0% | -8.3 pts [-27.1, +8.3] |
| All 16: Top-1 (guardrail) | 95.8% | 97.9% | |
| **Deploy is a distractor (8):** runs with a wrong rollback | 45.8% | **20.8%** | -25.0 pts [-50.0, -8.3] |
| Distractor: runs with a wrong action | 50.0% | 29.2% | -20.8 pts [-45.8, +4.2] |
| **Deploy is the cause (8):** correct rollback present (first key action) | 91.7% | **100.0%** | +8.3 pts [+0.0, +20.8] |
| Cause: remediation correct | 4.2% | 25.0% | +20.8 pts [+4.2, +37.5] |

- **Reading it.** v3 halves wrong rollbacks without becoming reluctant to roll
  back when the deploy is the cause. Every incident whose wrong-rollback rate
  changed improved (4 of 16, none worse), but with 16 incidents the paired
  sign-flip test gives p = 0.13, so this is a consistent improvement on a small
  targeted set, not a proven one. Three runs (2 v2, 1 v3) hit the existing RCA
  structured-output fallback (malformed JSON from Haiku) and are kept, as real
  behavior.
- **Kafka case with v3** (`summary_case_before_vs_v3.json`): checks 10, 8 and
  8 of 10; judge correct, correct, partial; all three roll back first with no
  runbook example names. One run recommends a wrong action, and two drop the
  addr-verify bound.

## v4: three-part plans (not adopted)

Every v3 plan used all 8 allowed steps, and key-action coverage fell with the
action's position (dev: 79%, 67%, 49% for the 1st, 2nd and 3rd key action);
the later actions are usually prevention. v4 split the output into three
structured parts (stop the impact 1-3, fix the cause 1-3, prevent recurrence
1-2, at least one), told the model to use as few steps as the fix needs, and
tightened the capacity rule (raise a limit only if a confirmed cause says it
is too low for normal load).

Dev, v3 -> v4 (25 x 3; `summary_dev_v3_vs_v4.json`): key actions covered
0.651 -> 0.538 (-0.113 [-0.180, -0.044], p = 0.004), correct 24.0% -> 14.7%,
runs with a wrong action 21.3% -> 16.0% (noise), wrong rollbacks 0.0% -> 8.0%,
Top-1 100% both. Plans shrank from 8 steps to 4.5 on average (3-7) and lost
real fix steps with the padding: coverage of the 2nd key action fell from 67%
to 43%, and the prevention part did not help the 3rd (49% -> 41%). Kafka case:
checks 8, 7, 7 of 10, judge correct, partial, partial
(`summary_case_before_vs_v4.json`). Not adopted; the code is kept in its own
commit and reverted to v3 in the next.

## v5: one prevention line (not adopted)

v3 unchanged except one line: at least one of the last steps must prevent the
cause from coming back (an alert, a test or validation, a guard). Dev, v3 ->
v5 (25 x 3; `summary_dev_v3_vs_v5.json`): key actions covered 0.651 -> 0.619
(-0.032 [-0.076, +0.012], p = 0.17), coverage of the 3rd key action 49% -> 52%
but of the 2nd 67% -> 57% (plans still used all 8 steps, so the extra step
displaced a fix step), correct 24.0% both, runs with a wrong action 21.3% ->
26.7% (noise), Top-1 100% both. Kafka case: checks 10, 9, 9 of 10
(`summary_case_before_vs_v5.json`). No measurable gain; not adopted, kept in
its own commit and reverted. After v4 and v5, prompt changes on gpt-4o-mini
had stopped raising key-action coverage (about 0.65 on dev).

## gpt-4o for the remediation step (not adopted)

Same v3 prompt, remediation model gpt-4o (`gpt-4o-2024-08-06`) through the new
`MODEL_REMEDIATION` setting (empty by default, meaning `MODEL_AGENTS`, so
production stays on gpt-4o-mini); triage and the RCA model unchanged, and the
judge stays on a different provider (Claude Haiku 5.5). gpt-4o is priced at
$2.50 / $10 per million input / output tokens in `pricing.py`.

| | gpt-4o-mini (v3) | gpt-4o | Difference |
|---|---|---|---|
| **Dev** (25 x 3; `summary_dev_v3_vs_v3_gpt4o.json`): key actions covered | 0.651 | 0.711 | +0.060 [-0.011, +0.133], p = 0.14, +13/-5 |
| Dev: 3rd key action covered | 49% | 61% | |
| Dev: runs with a wrong action | 21.3% | 14.7% | -6.7 pts [-16.0, +2.7], p = 0.28 |
| Dev: remediation correct | 24.0% | 29.3% | +5.3 pts, p = 0.51 |
| **Held-out** (16 x 3, once; `summary_heldout_v3_vs_v3_gpt4o*.json`): key actions covered | 0.568 | 0.582 | +0.014 [-0.097, +0.118], p = 0.86 |
| Held-out: runs with a wrong action | 25.0% | 29.2% | +4.2 pts, p = 0.81 |
| Held-out: runs with a wrong rollback | 12.5% | 14.6% | +2.1 pts, p = 1.0 |
| Held-out, deploy is a distractor: key actions covered | 0.479 | 0.653 | +0.174 [+0.111, +0.236], p = 0.016 |
| Held-out, deploy is the cause: key actions covered | 0.656 | 0.510 | -0.146 [-0.292, -0.014], p = 0.16 |
| Held-out, deploy is the cause: correct rollback present | 100% | 100% | |
| Cost per analysis (system) | $0.0038 | $0.0127 (dev) / $0.0150 (held-out) | about 3.4-4x |

The dev gain was in the right direction on every metric but not significant,
so the decision rule was one independent check on the held-out set (not used
to tune this change), adopting gpt-4o only if the gain held there. It did not:
gpt-4o did better where the deploy is a distractor and worse on the other
key actions where the deploy is the cause, netting to no change, at 3-4x the
cost. Not adopted. The setting stays, off by default, so a model can be
compared again without code changes.

## Full system vs bare LLM, same remediation step (v3)

The README's bare-LLM row is the Phase 2 run, which used the original
remediation step, so it could not say whether retrieval and the graph help the
current step. This reran the `bare_llm` config (RCA and remediation only: no
triage, retrieval or graph) with the v3 step on the same incidents as the v3
full-system runs, and compared the two.

- **Runs.** `diagnosis_bare_v3_dev.jsonl` (25 dev incidents x 3) and
  `heldout_bare_v3.jsonl` (the 16-incident rollback set x 3), run once each on
  2026-11-29 at commit `c25222f` (clean `src/` and `scripts/`). From the v3
  runs to `c25222f`, `remediation.py` changed only in how its model is chosen
  (still gpt-4o-mini; both files record it), the RCA, graph and judge code is
  identical, and `eval_diagnosis.py` only gained API-outage handling. RCA:
  Claude Haiku 5.5. No errors; one fallback run in each file, kept as in the
  other runs. About $0.27 including judges.
- **Comparison.** `scripts/eval_remediation_report.py --after-config bare_llm`
  (the option was added for this; it pairs the full rows of one file with the
  bare rows of the other). Below, the difference is full minus bare.

| Full v3 vs bare LLM v3 | Full | Bare LLM | Full - bare [95% CI], p |
|---|---|---|---|
| **Dev** (25 x 3; `summary_dev_v3_full_vs_bare.json`): correct or partial | 96.0% | 85.3% | +10.7 pts [+5.3, +17.3], p = 0.008 |
| Dev: key actions covered | 0.651 | 0.560 | +0.091 [+0.016, +0.162], p = 0.033 |
| Dev: remediation correct | 24.0% | 16.0% | +8.0 pts [-4.0, +20.0], p = 0.31 |
| Dev: runs with a wrong action | 21.3% | 24.0% | -2.7 pts [-13.3, +6.7], p = 0.82 |
| Dev: Top-1 | 100.0% | 98.7% | |
| Dev: evidence precision (micro-averaged) | 80.3% | 87.8% | |
| **Rollback set** (16 x 3; `summary_heldout_v3_full_vs_bare.json`): key actions covered | 0.568 | 0.488 | +0.080 [-0.017, +0.174], p = 0.13 |
| Rollback set: remediation correct | 14.6% | 4.2% | +10.4 pts [-4.2, +25.0], p = 0.31 |
| Rollback set: correct or partial | 93.8% | 93.8% | 0 |
| Rollback set: runs with a wrong action | 25.0% | 22.9% | +2.1 pts [-14.6, +18.8], p = 1.0 |
| Rollback set: runs with a wrong rollback | 12.5% | 8.3% | +4.2 pts [-6.2, +16.7], p = 0.75 |
| Rollback set: first key action covered | 77.1% | 91.7% | -14.6 pts [-29.2, -4.2], p = 0.063 |
| Deploy is the cause (8): key actions covered | 0.656 | 0.500 | +0.156 [+0.056, +0.281], p = 0.031 |
| Deploy is the cause: remediation correct | 25.0% | 0.0% | +25.0 pts [+8.3, +45.8], p = 0.13 |
| Deploy is a distractor (8): first key action covered | 54.2% | 83.3% | -29.2 pts [-54.2, -12.5], p = 0.062 |
| Deploy is a distractor: key actions covered | 0.479 | 0.476 | 0 |
| Rollback set: Top-1 | 97.9% | 97.9% | |
| p50 latency / cost per run (dev) | 16.2 s / $0.0039 | 9.4 s / $0.0012 | |

- **With the same remediation step, the full system's plans are better on
  dev:** more plans correct or partial (+10.7 points, p = 0.008) and more of
  the key actions (+0.091, p = 0.033), without more wrong actions (21.3% vs
  24.0%). The earlier gap in wrong actions (42.7% vs 18.7%) compared the v2
  full system with a bare LLM on the original step; with v3 on both sides it
  is gone.
- **Dev favors the full system somewhat:** v3 was designed on dev with the
  full config. On the rollback set, which was not used to tune anything, the
  direction holds for key actions (+0.080) and fully correct plans (+10.4
  points) but is not significant with 16 incidents; it is clear where the
  deploy is the cause (+0.156, p = 0.031).
- **Where the deploy is a distractor, the bare LLM more often includes the
  first key action** (the real fix): 83.3% vs 54.2% of runs (p = 0.062). With
  runbooks in context the full system more often leads with something else.
  This is the next thing to look at.
- Top-1 still ties, and the bare LLM is about 40% faster at a third of the
  cost. Evidence precision is higher for the bare LLM on dev (87.8% vs
  80.3%, micro-averaged, not paired); not investigated yet.

## Limitations

- The rollback held-out set is 16 incidents aimed at one failure, drafted by
  a Claude model (the RCA model is also Claude); it is a stress set, not a
  replacement benchmark.
- 25 incidents per split: differences under about 10 points on run-level
  rates are within noise here.
- The remediation judge is an LLM; its 20% hand audit (Phase 2) is still open.
- The Kafka case was rebuilt from a description of the demo run; it checks
  for the specific failures seen, not general quality.
- The wrong-rollback and invented-version rates use a regex over the answer
  key's wrong actions and the plan's steps (`scripts/eval_remediation_report.py`).

## Next

- Remaining wrong rollbacks (12.5% of held-out runs): read which ones remain
  before changing the rule again.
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
| `heldout_rollback.jsonl` | the 16-incident rollback held-out set | |
| `results/heldout_v2.jsonl` | v2 on the held-out set | held-out-set commit (v2 `remediation.py`) |
| `results/diagnosis_after_v3_dev.jsonl`, `results/case_after_v3.jsonl`, `results/heldout_v3.jsonl` | v3 | v3 commit |
| `results/diagnosis_after_v4_dev.jsonl`, `results/case_after_v4.jsonl` | v4 (not adopted) | v4 experiment commit |
| `results/diagnosis_after_v5_dev.jsonl`, `results/case_after_v5.jsonl` | v5 (not adopted) | v5 experiment commit |
| `results/diagnosis_after_v3_gpt4o_dev.jsonl`, `results/case_after_v3_gpt4o.jsonl`, `results/heldout_v3_gpt4o.jsonl` | v3 prompt, gpt-4o remediation (not adopted) | `MODEL_REMEDIATION` commit |
| `results/diagnosis_after_v3_dev_discarded_usage_limit.jsonl` | 4 v3 dev runs that hit the API usage limit (set aside, rerun) | v3 commit |
| `results/diagnosis_bare_v3_dev.jsonl`, `results/heldout_bare_v3.jsonl` | bare LLM with the v3 step (no retrieval or graph) | `c25222f` |
| `results/summary_*.json` | the comparisons above, written by `scripts/eval_remediation_report.py --json` | |

Each results file's `_meta.code_fingerprint` matches the code of the commit
listed. The report script gained the rollback metrics, and later the held-out
set, `--kind` and the first-key-action metric, after the runs; it only reads
the raw files.

> Reproduce: `scripts/eval_diagnosis.py --retrieval-experiment current --split dev --configs full --runs 3`
> (and `--incidents-file data/eval/remediation/cases.jsonl` for the Kafka case),
> then `scripts/eval_remediation_report.py --before ... --after ...`. About $0.37
> per 75-run split, judges included.
