"""List prices used to estimate what each eval run costs.

USD per million tokens (input, output), as published on 2026-11-28. These are
estimates for comparing configurations, not a bill: check the providers'
pricing pages before quoting a figure.
"""
from __future__ import annotations

PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5": (1.00, 5.00),
    # Prompts of 100K tokens or fewer; every RCA prompt here is far below that.
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-4o-mini": (0.15, 0.60),
    # Added 2026-11-29 for the remediation model comparison; list price as
    # known then, not re-checked against OpenAI's pricing page.
    "gpt-4o": (2.50, 10.00),
}

# Cohere rerank-english-v3.0: $2.00 per 1,000 searches (one query, up to 100 docs).
COHERE_RERANK_PER_SEARCH = 0.002
# Cohere embed-english-v3.0: $0.10 per million tokens. A search query is ~30 tokens.
COHERE_EMBED_PER_QUERY = 30 / 1_000_000 * 0.10


def price_for(model: str) -> tuple[float, float] | None:
    """Prices for a model name, matching dated ids such as claude-haiku-4-5-20251001."""
    for prefix in sorted(PRICES_PER_MTOK, key=len, reverse=True):
        if model.startswith(prefix):
            return PRICES_PER_MTOK[prefix]
    return None


def usage_cost(usage_by_model: dict[str, dict]) -> tuple[float, list[str]]:
    """Cost of a LangChain usage-metadata dict ({model: {input_tokens, output_tokens}}).

    Returns (usd, models_without_a_price). Unpriced models count as $0 and are
    reported so a summary can flag the gap instead of hiding it.
    """
    total = 0.0
    unpriced: list[str] = []
    for model, usage in usage_by_model.items():
        price = price_for(model)
        if price is None:
            unpriced.append(model)
            continue
        total += usage.get("input_tokens", 0) / 1e6 * price[0]
        total += usage.get("output_tokens", 0) / 1e6 * price[1]
    return total, unpriced
