"""Code-retrieval evaluation harness.

A small, offline, dependency-free harness for measuring *retrieval* quality — "did we
surface the right file/symbol for this query?" — so accuracy claims are provable and
regressions are caught.

It follows the SWE-bench / Agentless / SweRank localization protocol: queries come from
real commit messages or issues, and ground truth is the set of files (and optionally
symbols) those commits changed. Metrics are the standard localization set: recall@k,
hit@k (Acc@k), MRR, and nDCG@k.

The public pieces:

- :class:`EvalCase` / :func:`load_dataset` / :func:`save_dataset` — the dataset format.
- :func:`build_from_git` — mine a dataset from a repo's history (no network, no LLM).
- :func:`evaluate` — score one retriever (any ``search`` callable) against a dataset.
- :func:`compare_modes` — score dense-only vs BM25-only vs hybrid on one index, which is
  the built-in way to show fusion beats either modality alone.
"""

from __future__ import annotations

from coderag.eval.dataset import EvalCase, build_from_git, load_dataset, save_dataset
from coderag.eval.harness import (
    EvalResult,
    aggregate_by_mode,
    compare_modes,
    evaluate,
    mean_results,
)
from coderag.eval.metrics import hit_at_k, mrr, ndcg_at_k, recall_at_k

__all__ = [
    "EvalCase",
    "EvalResult",
    "aggregate_by_mode",
    "build_from_git",
    "compare_modes",
    "evaluate",
    "hit_at_k",
    "load_dataset",
    "mean_results",
    "mrr",
    "ndcg_at_k",
    "recall_at_k",
    "save_dataset",
]
