"""Eval dataset: a list of (query -> relevant files/symbols) cases, plus a git miner.

The dataset is plain JSONL so it's diffable, hand-editable, and easy to share. Each line
is one :class:`EvalCase`. :func:`build_from_git` synthesizes a dataset from a repo's own
history using the SWE-bench/SweRank recipe: the commit subject becomes the query and the
files that commit changed (that still exist at HEAD) become the ground truth.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

# Control-character delimiters for one-pass `git log` parsing — they never appear in
# real commit messages, so we don't have to escape file paths or message text.
_REC = "\x1e"  # between commits
_FLD = "\x1f"  # between fields within a commit header


@dataclass(slots=True)
class EvalCase:
    """One retrieval query and its ground-truth relevant items.

    ``relevant_files`` are repo-relative posix paths; ``relevant_symbols`` are optional
    qualified names (e.g. ``"Indexer._index_file"``) for function/class-level scoring.
    """

    query: str
    relevant_files: List[str]
    relevant_symbols: List[str] = field(default_factory=list)
    id: Optional[str] = None
    source: str = ""

    def as_dict(self) -> Dict[str, object]:
        d: Dict[str, object] = {
            "query": self.query,
            "relevant_files": self.relevant_files,
        }
        if self.relevant_symbols:
            d["relevant_symbols"] = self.relevant_symbols
        if self.id:
            d["id"] = self.id
        if self.source:
            d["source"] = self.source
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, object]) -> "EvalCase":
        files = d.get("relevant_files", [])
        symbols = d.get("relevant_symbols", [])
        return cls(
            query=str(d["query"]),
            relevant_files=[str(p) for p in files] if isinstance(files, list) else [],
            relevant_symbols=(
                [str(s) for s in symbols] if isinstance(symbols, list) else []
            ),
            id=str(d["id"]) if d.get("id") else None,
            source=str(d.get("source", "")),
        )


def load_dataset(path: Path | str) -> List[EvalCase]:
    """Load a JSONL dataset, skipping blank lines."""
    cases: List[EvalCase] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                cases.append(EvalCase.from_dict(json.loads(line)))
    return cases


def save_dataset(cases: Sequence[EvalCase], path: Path | str) -> None:
    """Write cases as JSONL (one compact JSON object per line)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for case in cases:
            fh.write(json.dumps(case.as_dict(), ensure_ascii=False) + "\n")


def _git(repo: Path, *args: str) -> str:
    """Run a git command in ``repo`` and return stdout (raises on failure)."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def build_from_git(
    repo: Path | str,
    *,
    max_cases: int = 200,
    extensions: Optional[Sequence[str]] = None,
    max_files_per_commit: int = 5,
    min_query_len: int = 12,
    commit_scan_limit: int = 2000,
) -> List[EvalCase]:
    """Mine an eval dataset from a repo's commit history.

    For each non-merge commit, the subject line is the query and the changed files that
    (a) match ``extensions`` and (b) still exist at HEAD become the relevant set — so
    every ground-truth file is actually present in the index built from HEAD.

    Filtering mirrors SweRank/Agentless dataset construction: skip merges, reverts, and
    bot/automated commits; drop commits that touch too many files (``max_files_per_commit``
    — diffuse, weak signal) or none of the targeted extensions; and require a meaningful
    query (``min_query_len``).
    """
    repo = Path(repo)
    if extensions is None:
        from coderag.chunking.languages import extensions_for
        from coderag.config import DEFAULT_LANGUAGES

        extensions = extensions_for(DEFAULT_LANGUAGES)
    exts = {e if e.startswith(".") else f".{e}" for e in extensions}

    fmt = f"{_REC}%H{_FLD}%s{_FLD}%an"
    raw = _git(
        repo,
        "log",
        "--no-merges",
        f"-n{commit_scan_limit}",
        "--name-only",
        f"--pretty=format:{fmt}",
    )

    cases: List[EvalCase] = []
    for record in raw.split(_REC):
        if not record.strip() or len(cases) >= max_cases:
            continue
        header, _, body = record.partition("\n")
        parts = header.split(_FLD)
        if len(parts) < 3:
            continue
        sha, subject, author = parts[0], parts[1].strip(), parts[2].strip()

        if not _is_usable_query(subject, min_query_len) or _is_bot(author):
            continue

        files = [
            line.strip()
            for line in body.splitlines()
            if line.strip() and Path(line.strip()).suffix in exts
        ]
        # Keep only files that still exist at HEAD, so they're retrievable from the index.
        files = [f for f in files if (repo / f).exists()]
        if not files or len(files) > max_files_per_commit:
            continue

        cases.append(
            EvalCase(
                query=subject,
                relevant_files=files,
                id=sha[:12],
                source="git",
            )
        )
    return cases


def _is_usable_query(subject: str, min_len: int) -> bool:
    if len(subject) < min_len:
        return False
    low = subject.lower()
    # Reverts/merges/version bumps carry little localization signal.
    return not low.startswith(("revert", "merge", "bump", "release "))


def _is_bot(author: str) -> bool:
    low = author.lower()
    return "bot" in low or low in {"dependabot", "github-actions", "renovate"}
