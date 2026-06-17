"""Ranking metrics for code-retrieval localization.

All functions take ``ranked`` (a best-first list of retrieved item ids — file paths or
symbols, already deduplicated and order-preserving) and ``relevant`` (the set of
ground-truth ids). Items are compared by equality, so callers must normalize ids (e.g.
posix relative paths) before scoring.

These are the standard metrics used by SWE-bench localization work (Agentless, LocAgent,
SweRank) and the CoIR / CodeSearchNet benchmarks:

- ``recall_at_k`` — fraction of relevant items found in the top k.
- ``hit_at_k``    — 1.0 if *any* relevant item is in the top k (a.k.a. Acc@k / hit rate).
- ``mrr``         — reciprocal rank of the first relevant item.
- ``ndcg_at_k``   — rank-discounted gain with binary relevance.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence


def _dedup(ranked: Sequence[str]) -> list[str]:
    """Stable de-duplication, keeping the first (best) occurrence of each id."""
    seen: set[str] = set()
    out: list[str] = []
    for item in ranked:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def recall_at_k(ranked: Sequence[str], relevant: Iterable[str], k: int) -> float:
    """Fraction of relevant ids present in the top ``k`` retrieved ids."""
    rel = set(relevant)
    if not rel:
        return 0.0
    top = set(_dedup(ranked)[:k])
    return len(top & rel) / len(rel)


def hit_at_k(ranked: Sequence[str], relevant: Iterable[str], k: int) -> float:
    """1.0 if at least one relevant id is in the top ``k`` (Acc@k), else 0.0."""
    rel = set(relevant)
    if not rel:
        return 0.0
    return 1.0 if rel & set(_dedup(ranked)[:k]) else 0.0


def mrr(ranked: Sequence[str], relevant: Iterable[str], k: int | None = None) -> float:
    """Reciprocal rank of the first relevant id (0 if none within the cutoff)."""
    rel = set(relevant)
    if not rel:
        return 0.0
    ordered = _dedup(ranked)
    if k is not None:
        ordered = ordered[:k]
    for rank, item in enumerate(ordered, start=1):
        if item in rel:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked: Sequence[str], relevant: Iterable[str], k: int) -> float:
    """Normalized discounted cumulative gain at ``k`` with binary relevance."""
    rel = set(relevant)
    if not rel or k <= 0:
        return 0.0
    ordered = _dedup(ranked)[:k]
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, item in enumerate(ordered, start=1)
        if item in rel
    )
    ideal_hits = min(len(rel), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg else 0.0
