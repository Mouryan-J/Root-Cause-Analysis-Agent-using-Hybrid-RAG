# Sample incidents

`incidents.json` holds the sample incidents the app offers on the submit page
(`GET /samples`). They are four incidents from the **dev** split of the
diagnosis benchmark (`data/eval/phase2/diagnosis_incidents.jsonl`: P2-INC-008,
-025, -033, -027), with only the fields the system is shown: title,
description, service, severity, logs (timeline plus log lines) and metrics. The
hidden answer key (candidate causes, true cause, remediation key) is not
included. None of them is in the held-out test split.
