#!/usr/bin/env python
"""Run the retrieval eval across several repos and report a generalization view.

Single-repo tuning overfits (see docs/research/external-validation.md), so a config should
only be promoted to a default once it wins on the *average of repos*. This driver scores each
repo with the eval harness, prints a per-repo table, then a macro-averaged aggregate (each
repo weighted equally) so you can see at a glance which mode generalizes — and whether any
repo regresses.

It is manifest-driven so indexing (the slow part) is done once and reused:

    [
      {"name": "coderag",  "watched_dir": ".",          "dataset": "coderag/eval/datasets/coderag_self_symbols.jsonl"},
      {"name": "pydantic", "watched_dir": "/tmp/pydantic", "store_dir": "/tmp/pyd_store", "dataset": "/tmp/pyd_sym.jsonl"}
    ]

    python scripts/bench_multirepo.py --manifest repos.json --level symbol --adaptive

Each entry needs a ``dataset`` (or pass ``--build`` to mine a symbol dataset from the repo's
git history). ``store_dir`` defaults to ``<watched_dir>/.coderag-eval``. Pass ``--index`` to
(incrementally) build each index first; otherwise an existing index is assumed.
"""

from __future__ import annotations

import argparse
import json
from collections import OrderedDict
from pathlib import Path
from typing import List

from coderag.api import CodeRAG
from coderag.config import Config
from coderag.eval import build_from_git, compare_modes, load_dataset, save_dataset
from coderag.eval.harness import EvalResult, aggregate_by_mode, format_table


def _dataset_for(cr: CodeRAG, entry: dict, level: str, build: bool) -> Path:
    ds = entry.get("dataset")
    if ds and Path(ds).exists():
        return Path(ds)
    if not build:
        raise SystemExit(
            f"{entry['name']}: no dataset at {ds!r} (pass --build to mine one)."
        )
    out = Path(ds) if ds else Path(f"{entry['name']}-eval.jsonl")
    cases = build_from_git(
        cr.config.watched_dir, max_cases=200, symbols=level == "symbol"
    )
    indexed = set(cr.store.all_file_paths())
    cases = [
        c
        for c in cases
        if c.relevant_files and all(f in indexed for f in c.relevant_files)
    ]
    save_dataset(cases, out)
    print(f"    mined {len(cases)} case(s) -> {out}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", required=True, help="JSON list of repo entries.")
    ap.add_argument("--model", default="BAAI/bge-small-en-v1.5")
    ap.add_argument("--level", choices=("file", "symbol"), default="symbol")
    ap.add_argument("--ks", default="1,5,10")
    ap.add_argument("--adaptive", action="store_true")
    ap.add_argument("--rerank", action="store_true")
    ap.add_argument("--build", action="store_true", help="Mine a dataset if missing.")
    ap.add_argument(
        "--index", action="store_true", help="(Incrementally) index each repo first."
    )
    args = ap.parse_args()

    entries = json.loads(Path(args.manifest).read_text())
    ks = tuple(int(k) for k in args.ks.split(","))
    per_repo: "OrderedDict[str, List[EvalResult]]" = OrderedDict()

    for entry in entries:
        name = entry["name"]
        watched = Path(entry["watched_dir"]).expanduser().resolve()
        store = Path(entry.get("store_dir") or watched / ".coderag-eval")
        print(f"\n=== {name} === ({watched})")
        cfg = Config.from_env(
            provider="fastembed", model=args.model, watched_dir=watched, store_dir=store
        )
        cr = CodeRAG(cfg)
        if args.index:
            stats = cr.index()
            print(
                f"    indexed {stats.total_files} files / {stats.total_chunks} chunks"
            )
        ds = _dataset_for(cr, entry, args.level, args.build)
        cases = load_dataset(ds)

        reranker = None
        if args.rerank:
            from coderag.retrieval.rerank import get_reranker

            reranker = get_reranker(cfg.with_overrides(rerank=True))
        results = compare_modes(
            cr,
            cases,
            ks=ks,
            level=args.level,
            adaptive=args.adaptive,
            reranker=reranker,
        )
        per_repo[name] = results
        print(f"\n  {name}: {len(cases)} case(s)\n")
        print("  " + format_table(results).replace("\n", "\n  "))
        cr.close()

    if len(per_repo) > 1:
        print("\n=== AGGREGATE (macro-avg across repos, each weighted equally) ===\n")
        print(format_table(aggregate_by_mode(per_repo)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
