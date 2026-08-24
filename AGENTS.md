# Repository Guidelines

## Project Structure & Module Organization
- `coderag/api.py`: The `CodeRAG` facade — the public entry point every surface routes through.
- `coderag/config.py`, `coderag/types.py`: Immutable `Config` and shared dataclasses.
- `coderag/embeddings/`: `EmbeddingProvider` protocol + `fastembed` (default), `openai`, `fake`.
- `coderag/chunking/`: Symbol-aware chunking (`python_ast.py`, `treesitter.py`, line-window `base.py`).
- `coderag/store/`: `lance_store.py` — a single embedded LanceDB store (chunk metadata, BM25, and vectors).
- `coderag/retrieval/`: Hybrid dense + BM25 search fused with RRF.
- `coderag/indexer.py`, `coderag/watch.py`: Incremental indexing and the debounced watcher.
- `coderag/_ignore.py`: Shared ignore-glob matching used by both the indexer and `fs_search`.
- `coderag/fs_search.py`: Exact regex/glob search (ripgrep-backed, Python fallback) — the literal-match complement to hybrid search; powers the MCP `search_files` tool.
- `coderag/install.py`: `coderag install` — registers the MCP server into Claude Code / Hermes / Codex.
- `coderag/surfaces/`: `cli.py`, `http_api.py` (FastAPI), `webui.py`, `mcp_server.py` (MCP, for AI agents) — thin adapters over the facade.
- `tests/`: pytest suite (offline by default via the `fake` provider; real model behind `-m integration`).
- `example.env` → copy to `.env`; CI lives in `.github/`.

## Build, Test, and Development Commands
- Create env: `python -m venv venv && source venv/bin/activate`.
- Install: `pip install -e ".[dev,server,openai]"` (extras: `server`, `ui`, `openai`).
- Use it: `coderag index`, `coderag search "QUERY"`, `coderag watch`, `coderag serve`, `coderag ui`, `coderag status`.
- Tests: `pytest -m "not integration"` (fast/offline) or `pytest -m integration` (real fastembed).
- Quality: `ruff check . && ruff format --check . && mypy coderag` (ruff = lint + import-sort + format).

## Coding Style & Naming Conventions
- ruff handles format + lint + import sort (88-col code; config in `pyproject.toml`). Line length is formatter-owned.
- Typing: mypy (py311 target). Prefer typed signatures and concise docstrings.
- Indentation: 4 spaces. `snake_case` functions/files, `PascalCase` classes, `UPPER_SNAKE` constants.
- First-party module is `coderag`; surfaces must stay thin — no engine logic in `surfaces/`.

## Architecture Invariants
- One embedded LanceDB store holds metadata + BM25 + vectors; it's rebuildable by re-indexing from source.
- `chunks.id` is a store-managed integer id used as the fusion/hydrate key.
- Incremental indexing is delete-before-add (no duplicate/stale rows); unchanged files skip via size+mtime then content hash.
- Embedding dimension comes from the provider, not a constant; a model change clears the store for a clean re-index.

## Testing Guidelines
- Place tests in `tests/` as `test_*.py`; keep them deterministic and offline (use the `fake` provider fixture).
- Mark anything that downloads a model or hits the network with `@pytest.mark.integration` (deselected in CI).
- Mock OpenAI; never call the network in default tests.

## Commit & Pull Request Guidelines
- Conventional Commits: `feat:`, `fix:`, `docs:`, `ci:`, `refactor:`, `test:`.
- Before pushing: run the quality gate above and update docs when behavior changes.
- PRs: clear description, validation steps, screenshots/GIFs for UI changes, note config changes (`.env`).

## Security & Configuration Tips
- Never commit secrets. The default local provider needs no key; OpenAI is opt-in.
- The index/database live in `CODERAG_STORE_DIR` (default `<watched-dir>/.coderag/`, derived from the watched dir rather than the cwd, gitignored).
