"""Shared ignore-glob matching for indexing and exact filesystem search.

Both the :class:`~coderag.indexer.Indexer` and the exact filesystem search
(:mod:`coderag.fs_search`) must skip the *same* set of paths — vendored deps, VCS
directories, build output — or the two would disagree about what "the workspace" is.
The matching rule lives here so both callers stay in lock-step instead of each
re-implementing it.
"""

from __future__ import annotations

import fnmatch
from typing import Iterable, Set


def ignore_dir_names(ignore_globs: Iterable[str]) -> Set[str]:
    """Top-level directory names that can be pruned wholesale during a walk.

    Derived from ``"<name>/*"`` globs (e.g. ``"node_modules/*"`` -> ``"node_modules"``)
    so ``os.walk`` can drop the whole subtree without visiting every entry, and so a
    *nested* ``node_modules`` is ignored too (matched by path component, not just prefix).
    """
    return {g[:-2] for g in ignore_globs if g.endswith("/*") and "/" not in g[:-2]}


def is_ignored(rel: str, ignore_globs: Iterable[str], ignore_dirs: Set[str]) -> bool:
    """True if the POSIX relative path ``rel`` should be skipped.

    A path is ignored if any of its components is an ignored directory name, or if the
    whole relative path matches one of ``ignore_globs``.
    """
    parts = rel.split("/")
    if ignore_dirs.intersection(parts):
        return True
    return any(fnmatch.fnmatch(rel, g) for g in ignore_globs)
