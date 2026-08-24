#!/usr/bin/env python
"""Benchmark several local embedding models on a code-retrieval eval dataset.

For each model this indexes the target repo into an isolated store, then scores
dense-only / BM25-only / hybrid retrieval with the eval harness, and prints one combined
table. BM25 is model-independent (a useful constant baseline across rows).

Usage:
    python scripts/bench_embedders.py --repo . --dataset coderag/eval/datasets/coderag_self.jsonl \
        --models BAAI/bge-small-en-v1.5,jinaai/jina-embeddings-v2-base-code

This downloads each model once (no API key). Run it as the move #1 experiment: compare the
current default against a code-specific candidate and read the lift off the hybrid rows.
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from coderag.api import CodeRAG
from coderag.config import Config
from coderag.eval import compare_modes, load_dataset
from coderag.eval.harness import EvalResult


def _label(model: str, mode: str) -> str:
    short = model.split("/")[-1]
    return f"{short} · {mode}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=".", help="Codebase to index/evaluate.")
    ap.add_argument("--dataset", required=True, help="JSONL eval dataset.")
    ap.add_argument(
        "--models",
        default="BAAI/bge-small-en-v1.5,jinaai/jina-embeddings-v2-base-code",
        help="Comma-separated fastembed model ids.",
    )
    ap.add_argument("--ks", default="1,5,10", help="Comma-separated cutoffs.")
    ap.add_argument("--level", choices=("file", "symbol"), default="file")
    ap.add_argument(
        "--rerank",
        action="store_true",
        help="Also score a hybrid+rerank row per model (default reranker).",
    )
    ap.add_argument(
        "--rerank-models",
        default="",
        help="Comma-separated reranker ids; one hybrid+rerank row per reranker.",
    )
    ap.add_argument(
        "--adaptive",
        action="store_true",
        help="Also score an 'adaptive' row (query-type-aware fusion weighting).",
    )
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    cases = load_dataset(args.dataset)
    ks = tuple(int(k) for k in args.ks.split(","))
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    rerank_models = [m.strip() for m in args.rerank_models.split(",") if m.strip()]

    rows: list[EvalResult] = []
    for model in models:
        print(f"\n=== {model} ===  (indexing {repo.name} ...)")
        with tempfile.TemporaryDirectory(prefix="coderag-bench-") as store:
            cfg = Config.from_env(
                provider="fastembed",
                model=model,
                watched_dir=repo,
                store_dir=Path(store),
            )
            cr = CodeRAG(cfg)
            stats = cr.index()
            print(f"    {stats.total_files} files / {stats.total_chunks} chunks")

            # Baseline modes (dense / bm25 / hybrid), plus default reranker if --rerank.
            default_reranker = None
            if args.rerank:
                from coderag.retrieval.rerank import get_reranker

                default_reranker = get_reranker(cfg.with_overrides(rerank=True))
            for r in compare_modes(
                cr,
                cases,
                ks=ks,
                level=args.level,
                reranker=default_reranker,
                adaptive=args.adaptive,
            ):
                r.label = _label(model, r.label)
                rows.append(r)

            # One extra hybrid+rerank row per explicitly named reranker.
            for rm in rerank_models:
                from coderag.retrieval.rerank import CrossEncoderReranker

                print(f"    reranking with {rm} ...")
                reranker = CrossEncoderReranker(rm, cache_dir=cfg.cache_dir)
                res = compare_modes(
                    cr, cases, ks=ks, level=args.level, reranker=reranker, modes=()
                )
                for r in res:
                    r.label = _label(model, f"rerank:{rm.split('/')[-1]}")
                    rows.append(r)
            cr.close()

    from coderag.eval.harness import format_table

    print(f"\n{len(cases)} case(s), level={args.level}\n")
    print(format_table(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
