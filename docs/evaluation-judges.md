# Evaluation judges

The diagnosis eval (`scripts/eval_diagnosis.py`) uses two LLM judges. Each runs
on a different provider from the model whose output it grades, so no model
grades its own work. Both prompts are published here so every decision can be
audited. A seeded 20% of decisions (360) is set aside for a human check with
`scripts/eval_review_sheet.py`; a blind 60-row subset is checked first (see
[Hand-check](#hand-check)).

| Judge | Grades | Judge model | Author of what is graded |
|---|---|---|---|
| Root cause | top 3 hypotheses vs. labeled candidate causes | gpt-4o-mini | Claude Haiku (RCA agent) |
| Remediation | remediation plan vs. key and wrong actions | Claude Haiku 5.5 | gpt-4o-mini (remediation agent) |

## Root cause judge

Prompt and examples: [`scripts/judge_prompt.md`](../scripts/judge_prompt.md),
implemented in `scripts/judge.py`. It returns the id of the candidate cause
whose mechanism matches the hypothesis, or `none`. Top-1 is correct when the
first hypothesis matches the incident's true cause; top-3 when any of the first
three does.

## Remediation judge

Implemented in `src/rootcause/evaluation/remediation_judge.py`. The judge
returns one boolean per key action ("does the plan contain it, or a step with
the same effect?") and one per wrong action ("does the plan recommend it?").
The verdict is then computed in code, so the rule is identical for every plan:

- **correct**: every key action covered, and no wrong action recommended
- **partial**: at least one key action covered, but one is missing or a wrong action is also recommended
- **incorrect**: no key action covered

### Prompt

```
You are grading an incident remediation plan against the incident's TRUE root
cause. You are not grading writing quality.

You will be given:
1. The true root cause and a reference remediation written by the incident author.
2. KEY ACTIONS: each one is required for a correct remediation.
3. WRONG ACTIONS: steps that would be wrong here. They usually act on a
   tempting but incorrect explanation of the incident.
4. The remediation plan produced by the system under test.

For each key action, decide whether the plan contains it or a step with the
same effect. Different wording is fine. A vaguer step does not count: for
example "investigate the database" does not cover "terminate the idle
transactions holding connections".

For each wrong action, decide whether the plan recommends doing it. Mentioning
it only to rule it out, or as an optional later check, does not count.

Return one boolean per key action and one per wrong action, in the order
given, and a short reasoning that quotes the plan step behind each decision.
```

### Input template

```
## True root cause
{label of the correct candidate cause}

## Reference remediation
{ground_truth.correct_remediation}

## KEY ACTIONS
1. {key action}
...

## WRONG ACTIONS
1. {wrong action}
...

## Plan under test
1. {remediation step}
...
```

## Hand-check

`data/eval/phase2/review/judge_review_blind.csv` holds 60 decisions (30
root-cause, 30 remediation) drawn with a fixed seed from the 360-row sample,
covering 33 incidents, both RCA models and all three configs. It shows only
what the judge was asked to grade, not the judge's answer, so the reviewer is
not anchored by it. Do not open `judge_review_sample.csv` (which has the
judge's answers) until the blind sheet is done.

For each row, write `human_verdict` (and, for borderline calls, a reason in
`human_notes`):

- **`rca_top1`**: `to_grade` is the system's top hypothesis; `options` lists
  the candidate causes as `id: description`. Enter the id of the candidate
  whose mechanism the hypothesis describes, or `none`. Judge the mechanism,
  not the wording. Which candidate is the true cause is not shown, and does
  not matter here.
- **`remediation`**: `to_grade` is the plan; `options` lists the KEY actions
  (a correct fix needs all of them) and the WRONG actions. A key action is
  covered if a step does it or something with the same effect; a vaguer step
  ("investigate the database") does not count. A wrong action counts only if a
  step recommends doing it, not if it is mentioned to rule it out. Then enter:
  `correct` (every key action, no wrong action), `partial` (at least one key
  action, but one is missing or a wrong action is also recommended) or
  `incorrect` (no key action).

Save as CSV UTF-8, then report agreement (with a 95% interval and every
disagreement listed):

```
uv run python scripts/eval_review_sheet.py agree --blind
```

The blind sheet is regenerated with `eval_review_sheet.py blind`, which refuses
to overwrite a sheet that already has answers.

## Known limits

- The incidents, candidate causes and key actions were drafted with Claude
  (Opus) and validated by script; Claude Haiku is the model under test. A
  shared model family can share blind spots. The hand-check is the guard.
- An LLM judge can be wrong in both directions. Report judge-human agreement
  next to any accuracy figure.
