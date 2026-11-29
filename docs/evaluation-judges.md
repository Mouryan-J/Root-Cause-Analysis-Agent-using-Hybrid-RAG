# Evaluation judges

The diagnosis eval (`scripts/eval_diagnosis.py`) uses two LLM judges. Each runs
on a different provider from the model whose output it grades, so no model
grades its own work. Both prompts are published here so every decision can be
audited, and 20% of decisions are hand-checked with
`scripts/eval_review_sheet.py`.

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

## Known limits

- The incidents, candidate causes and key actions were drafted with Claude
  (Opus) and validated by script; Claude Haiku is the model under test. A
  shared model family can share blind spots. The hand-check is the guard.
- An LLM judge can be wrong in both directions. Report judge-human agreement
  next to any accuracy figure.
