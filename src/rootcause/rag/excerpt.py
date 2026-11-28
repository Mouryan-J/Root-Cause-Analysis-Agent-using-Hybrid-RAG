"""Build document excerpts for LLM prompts without losing remediation steps.

Every runbook starts its "## Remediation Steps" section 1,245-1,814 characters
in. The old fixed cutoffs (1,200 chars at retrieval, 800 for diagnosis, 600 for
remediation) therefore removed the remediation steps from every runbook before
any model saw them.
"""
from __future__ import annotations

import re

# Large enough to hold every current runbook whole (the longest is ~3.1K chars).
DOC_EXCERPT_CHARS = 4000

_REMEDIATION_HEADING = re.compile(r"^##[ \t]+Remediation\b[^\n]*$", re.MULTILINE | re.IGNORECASE)
_H2_HEADING = re.compile(r"^##[ \t]+\S", re.MULTILINE)
_GAP = "\n\n[...]\n\n"


def make_excerpt(content: str, max_chars: int = DOC_EXCERPT_CHARS) -> str:
    """Return at most ``max_chars`` of ``content``, keeping the Remediation section.

    Short documents come back unchanged. For longer ones the "## Remediation ..."
    section (up to the next level-2 heading) is always kept, and the text before
    it is trimmed to fit, with "[...]" marking the cut.
    """
    if len(content) <= max_chars:
        return content

    heading = _REMEDIATION_HEADING.search(content)
    if heading is None:
        return content[:max_chars]

    next_h2 = _H2_HEADING.search(content, heading.end())
    section_end = next_h2.start() if next_h2 else len(content)
    section = content[heading.start():section_end].rstrip()

    budget = max_chars - len(section) - len(_GAP)
    if budget <= 0:
        return section[:max_chars]
    if heading.start() <= budget:
        # Everything before the section fits; only the text after it is dropped.
        return content[: heading.start()] + section
    return content[:budget].rstrip() + _GAP + section
