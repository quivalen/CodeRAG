"""Run a retriever against an eval dataset and report localization metrics.

:func:`evaluate` scores any ``search`` callable; :func:`compare_modes` is the convenience
that scores dense-only, BM25-only, and hybrid retrieval on a single index — the built-in
way to demonstrate that fusion beats either modality alone.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Sequence, Tuple

from coderag.eval.dataset import EvalCase
from coderag.eval.metrics import hit_at_k, mrr, ndcg_at_k, recall_at_k
from coderag.types import SearchHit

if TYPE_CHECKING:
    from coderag.api import CodeRAG
    from coderag.retrieval.rerank import Reranker

# A retriever: given a query and a result count, return ranked hits (best-first).
SearchFn = Callable[[str, int], List[SearchHit]]

# (label, dense_weight, lexical_weight) — the three retrieval modes we contrast.
DEFAULT_MODES: Tuple[Tuple[str, float, float], ...] = (
    ("dense", 1.0, 0.0),
    ("bm25", 0.0, 1.0),
    ("hybrid", 1.0, 1.0),
)

DEFAULT_KS: Tuple[int, ...] = (1, 5, 10)


@dataclass(slots=True)
class EvalResult:
    """Aggregate metrics for one retriever over one dataset."""

    label: str
    level: str  # "file" | "symbol"
    n: int  # number of scored cases
    ks: Tuple[int, ...]
    recall: Dict[int, float] = field(default_factory=dict)
    hit: Dict[int, float] = field(default_factory=dict)
    ndcg: Dict[int, float] = field(default_factory=dict)
    mrr: float = 0.0

    def as_dict(self) -> Dict[str, object]:
        return {
            "label": self.label,
            "level": self.level,
            "n": self.n,
            "mrr": round(self.mrr, 4),
            "recall": {k: round(v, 4) for k, v in self.recall.items()},
            "hit": {k: round(v, 4) for k, v in self.hit.items()},
            "ndcg": {k: round(v, 4) for k, v in self.ndcg.items()},
        }


def _ranked_ids(hits: Sequence[SearchHit], level: str) -> List[str]:
    """Project hits onto the id space being scored (file paths or symbols)."""
    if level == "symbol":
        return [h.symbol for h in hits if h.symbol]
    return [h.path for h in hits]


def _relevant_ids(case: EvalCase, level: str) -> List[str]:
    return case.relevant_symbols if level == "symbol" else case.relevant_files


def evaluate(
    search_fn: SearchFn,
    cases: Sequence[EvalCase],
    *,
    label: str = "retriever",
    ks: Sequence[int] = DEFAULT_KS,
    level: str = "file",
) -> EvalResult:
    """Score ``search_fn`` over ``cases`` at ``level`` ("file" or "symbol").

    Cases with no ground-truth ids at the requested level are skipped (so a file-only
    dataset can still be scored at the symbol level without penalizing the retriever).
    """
    ks = tuple(sorted(set(ks)))
    fetch = max(ks)
    recall_sum = {k: 0.0 for k in ks}
    hit_sum = {k: 0.0 for k in ks}
    ndcg_sum = {k: 0.0 for k in ks}
    mrr_sum = 0.0
    scored = 0

    for case in cases:
        relevant = _relevant_ids(case, level)
        if not relevant:
            continue
        ranked = _ranked_ids(search_fn(case.query, fetch), level)
        for k in ks:
            recall_sum[k] += recall_at_k(ranked, relevant, k)
            hit_sum[k] += hit_at_k(ranked, relevant, k)
            ndcg_sum[k] += ndcg_at_k(ranked, relevant, k)
        mrr_sum += mrr(ranked, relevant, fetch)
        scored += 1

    n = max(scored, 1)
    return EvalResult(
        label=label,
        level=level,
        n=scored,
        ks=ks,
        recall={k: recall_sum[k] / n for k in ks},
        hit={k: hit_sum[k] / n for k in ks},
        ndcg={k: ndcg_sum[k] / n for k in ks},
        mrr=mrr_sum / n,
    )


def compare_modes(
    cr: "CodeRAG",
    cases: Sequence[EvalCase],
    *,
    ks: Sequence[int] = DEFAULT_KS,
    level: str = "file",
    modes: Sequence[Tuple[str, float, float]] = DEFAULT_MODES,
    reranker: Optional["Reranker"] = None,
    adaptive: bool = False,
    graph: bool = False,
) -> List[EvalResult]:
    """Score dense-only vs BM25-only vs hybrid on the already-built index of ``cr``.

    The index is mode-independent — the dense/lexical weights only affect query-time RRF
    fusion — so we reuse one provider/store/vector index and just swap the fusion weights.
    When ``reranker`` is given, an extra ``hybrid+rerank`` row is appended; when ``adaptive``
    is set, an ``adaptive`` row uses query-type-aware fusion weighting; when ``graph`` is set,
    a ``hybrid+graph`` row adds 1-hop symbol-graph neighbor expansion. All comparable on the
    same index.
    """
    from coderag.retrieval.search import HybridSearcher

    results: List[EvalResult] = []
    for label, dense_w, lexical_w in modes:
        # Fixed modes must isolate the weights, so force the optional stages off here.
        cfg = cr.config.with_overrides(
            dense_weight=dense_w,
            lexical_weight=lexical_w,
            adaptive_fusion=False,
            graph_expansion=False,
        )
        searcher = HybridSearcher(cfg, cr.provider, cr.store, cr.vectors)
        results.append(
            evaluate(searcher.search, cases, label=label, ks=ks, level=level)
        )
    if adaptive:
        cfg = cr.config.with_overrides(adaptive_fusion=True, graph_expansion=False)
        searcher = HybridSearcher(cfg, cr.provider, cr.store, cr.vectors)
        results.append(
            evaluate(searcher.search, cases, label="adaptive", ks=ks, level=level)
        )
    if graph:
        cfg = cr.config.with_overrides(
            dense_weight=1.0,
            lexical_weight=1.0,
            adaptive_fusion=False,
            graph_expansion=True,
        )
        searcher = HybridSearcher(cfg, cr.provider, cr.store, cr.vectors)
        results.append(
            evaluate(searcher.search, cases, label="hybrid+graph", ks=ks, level=level)
        )
    if reranker is not None:
        cfg = cr.config.with_overrides(
            dense_weight=1.0,
            lexical_weight=1.0,
            adaptive_fusion=False,
            graph_expansion=False,
        )
        searcher = HybridSearcher(
            cfg, cr.provider, cr.store, cr.vectors, reranker=reranker
        )
        results.append(
            evaluate(searcher.search, cases, label="hybrid+rerank", ks=ks, level=level)
        )
    return results


def mean_results(results: Sequence[EvalResult], *, label: str = "mean") -> EvalResult:
    """Macro-average several results (same ks/level) into one.

    Each input is weighted equally — so when averaging one mode across repos, a large repo
    doesn't dominate. That's the right lens for *generalization*: a config should win on the
    average of repos, not just the biggest one. ``n`` carries the total case count.
    """
    if not results:
        raise ValueError("mean_results: no results to average")
    ks = results[0].ks
    m = len(results)
    return EvalResult(
        label=label,
        level=results[0].level,
        n=sum(r.n for r in results),
        ks=ks,
        recall={k: sum(r.recall[k] for r in results) / m for k in ks},
        hit={k: sum(r.hit[k] for r in results) / m for k in ks},
        ndcg={k: sum(r.ndcg[k] for r in results) / m for k in ks},
        mrr=sum(r.mrr for r in results) / m,
    )


def aggregate_by_mode(
    per_repo: "OrderedDict[str, Sequence[EvalResult]]", *, prefix: str = "mean"
) -> List[EvalResult]:
    """Group per-repo results by mode label and macro-average each across repos.

    Returns one row per mode (in first-seen order), e.g. ``mean:hybrid``, ``mean:adaptive`` —
    the aggregate view used to decide whether a config generalizes.
    """
    groups: "OrderedDict[str, List[EvalResult]]" = OrderedDict()
    for results in per_repo.values():
        for r in results:
            groups.setdefault(r.label, []).append(r)
    return [mean_results(rs, label=f"{prefix}:{mode}") for mode, rs in groups.items()]


def format_table(results: Sequence[EvalResult]) -> str:
    """Render results as a compact fixed-width table for the CLI."""
    if not results:
        return "(no results)"
    ks = results[0].ks
    headers = (
        ["mode", "n", "MRR"]
        + [f"R@{k}" for k in ks]
        + [f"nDCG@{k}" for k in ks]
        + [f"Hit@{k}" for k in ks]
    )
    rows = [headers]
    for r in results:
        rows.append(
            [r.label, str(r.n), f"{r.mrr:.3f}"]
            + [f"{r.recall[k]:.3f}" for k in ks]
            + [f"{r.ndcg[k]:.3f}" for k in ks]
            + [f"{r.hit[k]:.3f}" for k in ks]
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(headers))]
    lines = [
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows
    ]
    lines.insert(1, "  ".join("-" * w for w in widths))
    return "\n".join(lines)


def best_label(
    results: Sequence[EvalResult], *, metric: str = "ndcg", k: int = 10
) -> Optional[str]:
    """Label of the highest-scoring result by ``metric`` at ``k`` (MRR ignores ``k``)."""
    if not results:
        return None

    def score(r: EvalResult) -> float:
        if metric == "mrr":
            return r.mrr
        table = {"recall": r.recall, "hit": r.hit, "ndcg": r.ndcg}[metric]
        return table.get(k, table.get(max(r.ks), 0.0))

    return max(results, key=score).label
