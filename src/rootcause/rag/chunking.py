"""Split a markdown document into retrieval units, one per ``##`` section.

The first unit is the document's header (title and **Key:** metadata lines);
each later unit is one ``##`` section prefixed with the document title, so a
section still says which runbook it belongs to. Headings inside fenced code
blocks (e.g. a ``# comment`` in a bash snippet) never start a section.
"""
from __future__ import annotations

from rootcause.rag.loader import Document


def split_sections(doc: Document) -> list[str]:
    header: list[str] = []
    sections: list[list[str]] = []
    in_code = False
    for line in doc.content.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        if not in_code and line.startswith("## "):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
        else:
            header.append(line)

    units: list[str] = []
    head = "\n".join(header).strip()
    if head:
        units.append(head)
    for lines in sections:
        body = "\n".join(lines).strip()
        if body:
            units.append(f"# {doc.title}\n{body}")
    return units or [doc.content]
