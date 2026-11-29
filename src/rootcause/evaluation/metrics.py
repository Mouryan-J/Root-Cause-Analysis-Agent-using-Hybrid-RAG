"""Metric helpers shared by the retrieval and diagnosis evals."""
from __future__ import annotations

import math
import random
from collections.abc import Sequence


def recall_at_k(ranked: Sequence[str], expected: Sequence[str], k: int) -> float:
    """1.0 if any expected doc is in the top k, else 0.0."""
    return 1.0 if set(ranked[:k]) & set(expected) else 0.0


def reciprocal_rank(ranked: Sequence[str], expected: Sequence[str]) -> float:
    """1/rank of the first expected doc in ``ranked``, or 0.0 if none appears."""
    wanted = set(expected)
    for rank, doc_id in enumerate(ranked, 1):
        if doc_id in wanted:
            return 1.0 / rank
    return 0.0


def apply_floor(ranked: Sequence[str], scores: Sequence[float], floor: float) -> list[str]:
    """Docs whose rerank score is at least ``floor``, in rank order."""
    return [doc for doc, score in zip(ranked, scores, strict=True) if score >= floor]


def mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile (pct in 0..100)."""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[index]


def bootstrap_ci(
    values: Sequence[float], n_boot: int = 2000, alpha: float = 0.05, seed: int = 0
) -> tuple[float, float] | None:
    """Percentile bootstrap confidence interval for the mean.

    Pass one value per independent unit (for the diagnosis eval, the per-incident
    mean over its runs), not one per run: runs of the same incident are correlated.
    """
    if not values:
        return None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(rng.choice(values) for _ in range(n)) / n for _ in range(n_boot))
    lo = means[int(alpha / 2 * n_boot)]
    hi = means[min(n_boot - 1, int((1 - alpha / 2) * n_boot))]
    return lo, hi


def paired_sign_flip_p(diffs: Sequence[float], n_perm: int = 10_000, seed: int = 0) -> float | None:
    """Two-sided randomization test that a mean paired difference is zero.

    Pass one difference per independent unit (per incident: the "after" mean
    over its runs minus the "before" mean). Each permutation flips the sign of
    every difference with probability 1/2; the p-value counts permutations whose
    |sum| is at least the observed one, with the observed labelling included.
    """
    if not diffs:
        return None
    observed = abs(sum(diffs)) - 1e-12
    rng = random.Random(seed)
    hits = sum(
        abs(sum(d if rng.random() < 0.5 else -d for d in diffs)) >= observed for _ in range(n_perm)
    )
    return (hits + 1) / (n_perm + 1)
