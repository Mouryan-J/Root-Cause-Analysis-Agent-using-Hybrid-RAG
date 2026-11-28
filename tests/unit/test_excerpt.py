"""Runbook excerpts must never lose the Remediation Steps section."""
import re
import types

import pytest

from rootcause.rag.excerpt import DOC_EXCERPT_CHARS, make_excerpt
from rootcause.rag.loader import load_corpus

RUNBOOKS = [d for d in load_corpus() if d.source == "runbook"]


def _remediation_section(content: str) -> str:
    start = content.index("## Remediation")
    nxt = re.search(r"^##[ \t]+\S", content[start + 3:], re.MULTILINE)
    return content[start: start + 3 + nxt.start()].rstrip() if nxt else content[start:].rstrip()


def test_corpus_has_runbooks():
    assert len(RUNBOOKS) >= 25


@pytest.mark.parametrize("doc", RUNBOOKS, ids=lambda d: d.doc_id)
def test_default_excerpt_keeps_whole_remediation_section(doc):
    excerpt = make_excerpt(doc.content)
    assert _remediation_section(doc.content) in excerpt


@pytest.mark.parametrize("old_cutoff", [600, 800, 1200])
@pytest.mark.parametrize("doc", RUNBOOKS, ids=lambda d: d.doc_id)
def test_old_cutoffs_now_keep_remediation_section(doc, old_cutoff):
    """At the old cutoffs every runbook lost its remediation steps. The section
    is now kept, and only the text before it is trimmed."""
    section = _remediation_section(doc.content)
    assert section not in doc.content[:old_cutoff]  # the old bug, for the record
    excerpt = make_excerpt(doc.content, old_cutoff)
    if len(section) <= old_cutoff:
        assert section in excerpt
        assert len(excerpt) <= old_cutoff
    else:
        assert excerpt.startswith("## Remediation")
        assert len(excerpt) == old_cutoff


def test_short_content_is_unchanged():
    assert make_excerpt("short doc", 100) == "short doc"


def test_content_without_remediation_is_plain_truncation():
    content = "# Postmortem\n\n" + "x" * 500
    assert make_excerpt(content, 100) == content[:100]


def test_head_is_trimmed_with_marker_when_it_does_not_fit():
    content = "# T\n\n## Symptoms\n" + "s" * 300 + "\n\n## Remediation Steps\n1. do it\n\n## Prevention\n" + "p" * 200
    excerpt = make_excerpt(content, 120)
    assert "[...]" in excerpt
    assert excerpt.endswith("## Remediation Steps\n1. do it")
    assert "## Prevention" not in excerpt
    assert len(excerpt) <= 120


def test_default_limit_fits_every_runbook_whole():
    assert max(len(d.content) for d in RUNBOOKS) <= DOC_EXCERPT_CHARS


def test_retrieval_node_passes_remediation_steps(monkeypatch):
    from rootcause.agents import retrieval as retrieval_module
    from rootcause.rag.retriever import RetrievalResult

    doc = RUNBOOKS[0]
    result = RetrievalResult(doc.doc_id, doc.title, doc.content, "runbook", 0.9, {})
    fake_retriever = types.SimpleNamespace(
        retrieve=lambda query, top_k: [result],
        rerank=lambda query, results, cohere_api_key, top_k: results,
    )
    monkeypatch.setattr(retrieval_module, "get_retriever", lambda: fake_retriever)
    monkeypatch.setattr(
        retrieval_module, "get_service_dependencies", lambda s: {"depends_on": [], "depended_on_by": []}
    )

    out = retrieval_module.retrieval_node({"title": "t", "service": "svc", "search_query": "q"})
    assert _remediation_section(doc.content) in out["retrieved_docs"][0]["excerpt"]


def test_rca_prompt_includes_remediation_steps():
    from rootcause.agents.rca import _format_docs

    doc = RUNBOOKS[0]
    text = _format_docs([{"doc_id": doc.doc_id, "title": doc.title, "source": "runbook", "excerpt": doc.content}])
    assert _remediation_section(doc.content) in text


def test_remediation_prompt_and_fallback_include_runbook_steps(monkeypatch):
    from rootcause.agents import remediation as remediation_module

    doc = RUNBOOKS[0]
    docs = [{"doc_id": doc.doc_id, "title": doc.title, "source": "runbook", "excerpt": doc.content}]

    # Fallback path: numbered steps come from the Remediation section, which
    # the old 1,200-char excerpt never contained.
    fallback = remediation_module._fallback({"retrieved_docs": docs})
    assert fallback["remediation_steps"] != ["Refer to the retrieved runbooks for remediation guidance."]

    # LLM path: the prompt carries the whole Remediation section.
    captured = {}

    class FakeLLM:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            captured["prompt"] = messages[1]["content"]
            return remediation_module.RemediationOutput(remediation_steps=["s"], summary="x")

    import sys

    monkeypatch.setitem(sys.modules, "langchain_openai", types.SimpleNamespace(ChatOpenAI=lambda **kw: FakeLLM()))
    monkeypatch.setattr(
        remediation_module,
        "get_settings",
        lambda: types.SimpleNamespace(openai_api_key="fake", model_agents="fake-model"),
    )
    remediation_module.remediation_node({"retrieved_docs": docs, "root_causes": []})
    assert _remediation_section(doc.content) in captured["prompt"]
