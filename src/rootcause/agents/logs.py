"""Choose which log lines the LLM steps see when logs are too long to send whole.

Uploaded log files can be megabytes. The model gets at most LOG_EXCERPT_CHARS:
the first lines (context), every line that looks like a problem (errors,
warnings, timeouts, ...), and the last lines (the most recent state), in their
original order, with markers where lines were left out. Logs that already fit
are returned unchanged, so short logs behave exactly as before.
"""
from __future__ import annotations

import re

LOG_EXCERPT_CHARS = 6000
HEAD_LINES = 10
TAIL_LINES = 30

_SIGNAL = re.compile(
    r"error|fatal|panic|exception|traceback|critical|warn|fail|timeout|timed out|refused|denied|"
    r"oom|killed|unavailable|unreachable|exhaust|reject|overflow|deadlock|\b5\d\d\b",
    re.IGNORECASE,
)


def log_excerpt(logs: str | None, max_chars: int = LOG_EXCERPT_CHARS) -> str:
    if not logs:
        return ""
    if len(logs) <= max_chars:
        return logs
    lines = logs.splitlines()
    n = len(lines)
    head = set(range(min(HEAD_LINES, n)))
    tail = set(range(max(0, n - TAIL_LINES), n))
    signal = [i for i in range(n) if i not in head and i not in tail and _SIGNAL.search(lines[i])]

    def render(keep: set[int]) -> str:
        out, prev = [], -1
        for i in sorted(keep):
            if i != prev + 1:
                out.append(f"[... {i - prev - 1} lines omitted ...]")
            out.append(lines[i])
            prev = i
        if prev < n - 1:
            out.append(f"[... {n - 1 - prev} lines omitted ...]")
        return "\n".join(out)

    keep = head | tail
    # Add signal lines while they fit; the last ones are kept first (closest to the incident).
    for i in reversed(signal):
        if len(render(keep | {i})) > max_chars:
            break
        keep.add(i)
    text = render(keep)
    return text if len(text) <= max_chars else text[-max_chars:]
