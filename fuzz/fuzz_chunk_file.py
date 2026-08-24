#!/usr/bin/env python3
"""Atheris fuzz target for CodeRAG's source chunker.

``chunk_file`` is the most exposed parser in the engine: it ingests arbitrary
file contents from any watched repository and is contractually required to
*never* raise — a parse failure must degrade to line-window chunking, not crash
indexing (see ``coderag/chunking/__init__.py``). This harness feeds random bytes
as source text across every supported language and asserts that contract plus a
few structural invariants on the chunks it returns.

Run locally::

    pip install atheris
    python fuzz/fuzz_chunk_file.py -atheris_runs=50000

The same target is built for ClusterFuzzLite / OSS-Fuzz via ``.clusterfuzzlite/``.
"""

from __future__ import annotations

import sys

import atheris

with atheris.instrument_imports():
    from coderag.chunking import chunk_file, languages  # noqa: E402
    from coderag.config import Config  # noqa: E402

# Symbol-aware languages (Python via the stdlib ``ast``, plus the tree-sitter
# set) and one non-symbol language to exercise the line-window fallback path.
_LANGUAGES = sorted(languages.SYMBOL_LANGUAGES) + ["text"]
_CONFIG = Config()


def TestOneInput(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    language = _LANGUAGES[fdp.ConsumeIntInRange(0, len(_LANGUAGES) - 1)]
    text = fdp.ConsumeUnicodeNoSurrogates(fdp.remaining_bytes())

    # Contract: chunk_file never raises on arbitrary input (it falls back to
    # line windows when symbol extraction fails).
    chunks = chunk_file(text, language, _CONFIG)

    # Structural invariants every emitted chunk must satisfy.
    assert isinstance(chunks, list)
    for chunk in chunks:
        assert chunk.start_line >= 1
        assert chunk.end_line >= chunk.start_line


def main() -> None:
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
