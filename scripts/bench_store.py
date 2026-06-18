#!/usr/bin/env python
"""Throughput + memory benchmark for the indexing store, fully offline.

Generates a synthetic source tree (with junk dirs and a ``.gitignore`` to exercise
filtering) and indexes it with the ``fake`` embedding provider, so the numbers reflect the
store/pipeline path (LanceDB) rather than model speed or the network. Reports first-index
wall-time, files/sec, peak RSS, and incremental re-index time.

Usage:
    python scripts/bench_store.py --files 5000
    python scripts/bench_store.py --files 125000 --reindex-frac 0.01   # the real target
"""

from __future__ import annotations

import argparse
import resource
import shutil
import tempfile
import time
from pathlib import Path

from coderag.api import CodeRAG
from coderag.config import Config

_FUNC = "def func_{i}(x):\n    '''do {i}'''\n    return x + {i}\n\n"
_CLS = "class Thing{i}:\n    def m(self, v):\n        return v * {i}\n\n"


def _peak_rss_mb() -> float:
    # ru_maxrss is KiB on Linux, bytes on macOS — assume Linux (CI/servers).
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def make_tree(root: Path, n_files: int) -> None:
    """Write ``n_files`` small Python files across a few packages, plus ignorable junk."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".gitignore").write_text("build/\n*.log\n", encoding="utf-8")
    # Junk that filtering must skip (should NOT be indexed).
    for d in ("node_modules", ".cache", "site-packages", "build"):
        p = root / d / "junk.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("def junk():\n    return 0\n", encoding="utf-8")
    (root / "noisy.log").write_text("log line\n" * 50, encoding="utf-8")
    # Real source: spread across packages, a few functions/classes each (multi-chunk).
    per_pkg = 500
    for i in range(n_files):
        pkg = root / f"pkg_{i // per_pkg:04d}"
        pkg.mkdir(parents=True, exist_ok=True)
        body = "".join(_FUNC.format(i=j) for j in range(i % 5 + 2))
        body += "".join(_CLS.format(i=j) for j in range(i % 3 + 1))
        (pkg / f"mod_{i:06d}.py").write_text(body, encoding="utf-8")


def _cr(repo: Path, store: Path, workers: int, batch: int) -> CodeRAG:
    return CodeRAG(
        Config(
            provider="fake",
            watched_dir=repo,
            store_dir=store,
            index_workers=workers,
            embed_batch_size=batch,
        )
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--files", type=int, default=2000, help="Synthetic source files.")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument(
        "--reindex-frac",
        type=float,
        default=0.01,
        help="Fraction of files to touch for the incremental re-index pass.",
    )
    ap.add_argument("--keep", action="store_true", help="Keep the temp tree.")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="coderag-bench-"))
    repo, store = work / "repo", work / "store"
    try:
        t0 = time.monotonic()
        make_tree(repo, args.files)
        gen_s = time.monotonic() - t0
        print(f"Generated {args.files} files in {gen_s:.1f}s at {repo}")

        cr = _cr(repo, store, args.workers, args.batch)
        t0 = time.monotonic()
        stats = cr.index()
        full_s = time.monotonic() - t0

        # Junk dirs / .gitignore'd files are pruned during the walk (never counted), so
        # confirm none leaked into the index rather than reading it off files_skipped.
        leaked = [
            p
            for p in cr.store.all_file_paths()
            if any(
                seg in p
                for seg in ("node_modules", ".cache", "site-packages", "build/")
            )
        ]
        print("\n--- first full index ---")
        print(f"  files indexed : {stats.files_indexed}")
        print(f"  junk leaked   : {len(leaked)} (expect 0 — filtering works)")
        print(f"  chunks        : {stats.total_chunks}")
        print(f"  wall time     : {full_s:.1f}s")
        print(f"  throughput    : {stats.files_indexed / full_s:.0f} files/s")
        print(f"  peak RSS      : {_peak_rss_mb():.0f} MiB")
        size_mb = sum(p.stat().st_size for p in store.rglob("*") if p.is_file()) / 1e6
        print(f"  index on disk : {size_mb:.1f} MB")

        # Incremental: touch a fraction and re-index (exercises the stat fast-path).
        touched = max(1, int(args.files * args.reindex_frac))
        for i in range(touched):
            mod = repo / f"pkg_{i // 500:04d}" / f"mod_{i:06d}.py"
            mod.write_text(mod.read_text() + "\n# touch\n", encoding="utf-8")
        t0 = time.monotonic()
        rstats = cr.index()
        reindex_s = time.monotonic() - t0
        print(f"\n--- incremental re-index ({touched} changed) ---")
        print(f"  files indexed : {rstats.files_indexed}")
        print(f"  files skipped : {rstats.files_skipped}")
        print(f"  wall time     : {reindex_s:.2f}s")
        cr.close()
        return 0
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
