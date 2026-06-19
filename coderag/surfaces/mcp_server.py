"""MCP server surface (optional ``[mcp]`` extra).

Exposes CodeRAG to AI coding agents (Claude Code, Codex, Cursor, …) over the Model
Context Protocol so they can query a **warm, pre-indexed workspace** instead of running
slow, repeated grep/glob/read loops. The server is a persistent process: the embedding
model loads once at startup and every query is then a single fast in-process call
(FAISS ANN + BM25 + fusion), so retrieval is cheaper and faster than an agent's
multi-round shell search — the whole point of this surface.

Design: like the other surfaces (``cli``/``http_api``/``webui``), this is a thin adapter
over the :class:`coderag.api.CodeRAG` facade. Heavy imports (the ``mcp`` SDK) live inside
the functions so importing this module stays cheap and the ``[mcp]`` extra is only needed
to actually run it. The five tools route entirely through existing facade methods.

Note: this module intentionally does NOT use ``from __future__ import annotations`` — the
MCP SDK introspects the tools' real type hints to generate their input/output schemas.
"""

import json
import logging
import sys
import threading
import time
from typing import TYPE_CHECKING, List, Literal, Optional

from coderag.types import IndexProgress

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP

    from coderag.api import CodeRAG
    from coderag.types import SearchHit

logger = logging.getLogger(__name__)


def _notify(msg: str) -> None:
    """Surface a server lifecycle line on stderr.

    The stdio transport owns stdout (it is the MCP wire protocol), so anything meant for a
    human watching the server has to go to stderr — which is where agents capture server
    logs. Without this, a first run is silent through the model download and the initial
    index, so the agent looks hung. Also logged for structured-logging setups.
    """
    print(f"[coderag] {msg}", file=sys.stderr, flush=True)
    logger.info(msg)


_INSTRUCTIONS = (
    "CodeRAG indexes this workspace for fast search. Two complementary search tools, both "
    "preferable to grep/glob/find/read loops:\n"
    "- search_code: semantic + keyword (hybrid) search. Use it to find code by MEANING or "
    "by identifier ('where is retry/backoff handled?'). Returns ranked path:line results.\n"
    "- search_files: exact regex/glob search (ripgrep-backed). Use it to find a LITERAL "
    "string or pattern, or to locate files by name (target='files', e.g. '*_test.py').\n"
    "Then use get_file to read a precise range. Call index_status to check freshness — its "
    "'progress' object reports live indexing state (scanning/indexing/ready); semantic hits "
    "appear within seconds even while the initial index is still building."
)

# After this many identical consecutive search calls, the next one is blocked — a guard
# against an agent looping on the same fruitless query (mirrors Hermes' search_files).
_LOOP_LIMIT = 4


class _State:
    """Mutable server state shared between the tools and the background threads."""

    def __init__(self) -> None:
        self.indexing = False  # True while the initial/manual index runs
        # Live, pollable progress for the in-flight index (surfaced by index_status). Kept
        # alongside the bool so the legacy "indexing" flag on search results is unchanged.
        self.progress = IndexProgress()
        self.stop = threading.Event()  # set on shutdown to stop the watcher thread
        self._last_key: Optional[str] = None  # last search (tool, args) signature
        self._repeat = 0  # how many times in a row it has been issued

    def loop_block(self, key: str) -> bool:
        """Record a search call and report whether it should be blocked as a loop."""
        if key == self._last_key:
            self._repeat += 1
        else:
            self._last_key = key
            self._repeat = 1
        return self._repeat > _LOOP_LIMIT


def _truncate(text: str, max_lines: int) -> "tuple[str, bool]":
    lines = text.splitlines()
    if max_lines <= 0 or len(lines) <= max_lines:
        return text, False
    return "\n".join(lines[:max_lines]) + "\n…", True


def _format_hit(hit: "SearchHit", snippet_lines: int, full_text: bool) -> dict:
    """Compact, token-cheap projection of a SearchHit for an agent.

    Collapses the line range into a ``path:start-end`` location and truncates the snippet
    by default — the agent reads the location and calls ``get_file`` only for the chunk it
    actually wants, which is what makes this cheaper than dumping whole files.
    """
    if full_text:
        snippet, truncated = hit.text, False
    else:
        snippet, truncated = _truncate(hit.text, snippet_lines)
    return {
        "location": f"{hit.path}:{hit.start_line}-{hit.end_line}",
        "symbol": hit.symbol,
        "kind": hit.kind,
        "language": hit.language,
        "score": round(hit.score, 4),
        "similarity": round(hit.similarity, 4),
        "snippet": snippet,
        "truncated": truncated,
    }


def _filter_hits(
    hits: "List[SearchHit]",
    *,
    language: Optional[str],
    path_prefix: Optional[str],
    kind: Optional[str],
) -> "List[SearchHit]":
    """Best-effort post-filter (the searcher itself has no filters)."""
    out = hits
    if language:
        lang = language.lower()
        out = [h for h in out if h.language.lower() == lang]
    if kind:
        want = kind.lower()
        out = [h for h in out if h.kind.lower() == want]
    if path_prefix:
        out = [h for h in out if h.path.startswith(path_prefix)]
    return out


def _status_word(state: _State) -> str:
    return "in_progress" if state.indexing else "ready"


def _loop_error() -> dict:
    return {
        "error": (
            "Repeated identical search blocked (possible loop). Change the query/pattern, "
            "adjust filters, or switch between search_code and search_files."
        )
    }


def build_mcp(cr: "CodeRAG", *, state: Optional[_State] = None) -> "FastMCP":
    """Build the FastMCP server with CodeRAG's tools wired to the facade.

    Pure construction (no indexing, no transport), so tests can drive the tools in-memory.
    """
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    # Read-only tools (search/read/status) carry readOnlyHint so MCP clients (Claude Code,
    # Hermes, Codex) can treat them as safe; reindex mutates the index, so it does not.
    _READ_ONLY = ToolAnnotations(readOnlyHint=True)

    state = state or _State()
    snippet_lines = cr.config.mcp_snippet_lines
    mcp = FastMCP("coderag", instructions=_INSTRUCTIONS)

    @mcp.tool(annotations=_READ_ONLY)
    def search_code(
        query: str,
        top_k: int = 8,
        language: Optional[str] = None,
        path_prefix: Optional[str] = None,
        kind: Optional[str] = None,
        full_text: bool = False,
        offset: int = 0,
    ) -> dict:
        """Search the indexed workspace by meaning AND keyword (hybrid retrieval).

        Use this INSTEAD of grep/glob/read loops to locate code or text by MEANING: one
        fast call returns the most relevant chunks with exact ``path:start-end`` locations.
        Great for conceptual questions ("where is retry/backoff handled?") and identifiers.
        For an exact LITERAL string/regex or to find files by name, use ``search_files``.
        Snippets are truncated by default to stay token-cheap — pass ``full_text=true`` for
        the whole chunk, or call ``get_file`` for a precise range.

        Args:
            query: Natural-language question, or a code snippet/identifier to find.
            top_k: Maximum number of results to return (default 8).
            language: Restrict to one language tag (e.g. "python", "typescript").
            path_prefix: Restrict to paths starting with this prefix (e.g. "src/").
            kind: Restrict to a chunk kind ("function", "class", "method", "window").
            full_text: Return each chunk's full text instead of a truncated snippet.
            offset: Skip this many top results — for paging past an earlier call.
        """
        key = "search_code:" + json.dumps(
            [query, top_k, language, path_prefix, kind, full_text, offset],
            sort_keys=True,
        )
        if state.loop_block(key):
            return _loop_error()
        offset = max(0, offset)
        want = offset + top_k
        if language or path_prefix or kind:
            # The searcher can't filter, so pull a deeper pool and filter post-hoc.
            pool = max(want * 5, cr.config.fetch_k)
            filtered = _filter_hits(
                cr.search(query, top_k=pool),
                language=language,
                path_prefix=path_prefix,
                kind=kind,
            )
            window, more = filtered[offset:want], len(filtered) > want
        else:
            fetched = cr.search(query, top_k=want + 1)
            window, more = fetched[offset:want], len(fetched) > want
        out = {
            "query": query,
            "count": len(window),
            "offset": offset,
            "indexing": _status_word(state),
            "results": [_format_hit(h, snippet_lines, full_text) for h in window],
        }
        if more:
            out["next_offset"] = want
            out["hint"] = f"More results available. Use offset={want} to see more."
        return out

    @mcp.tool(annotations=_READ_ONLY)
    def search_files(
        pattern: str,
        target: str = "content",
        file_glob: Optional[str] = None,
        output_mode: str = "content",
        context: int = 0,
        limit: int = 50,
        offset: int = 0,
        ignore_case: bool = False,
    ) -> dict:
        """Exact regex/glob search over the workspace (ripgrep-backed).

        The literal-match complement to ``search_code``. Use this INSTEAD of
        grep/rg/find/ls to find an exact string or pattern, or to locate files by name.
        Honours the same ignore rules as the index (skips .git, node_modules, build, …).

        Args:
            pattern: A regex (``target="content"``) or a filename glob (``target="files"``).
            target: ``"content"`` (regex inside files) or ``"files"`` (find files by name).
            file_glob: For content search, restrict to files matching this glob (e.g. "*.py").
            output_mode: ``"content"`` (matching lines) | ``"files_only"`` | ``"count"``.
            context: Lines of context to include around each content match.
            limit: Page size (default 50).
            offset: Skip this many results — for paging past an earlier call.
            ignore_case: Case-insensitive matching.
        """
        key = "search_files:" + json.dumps(
            [
                pattern,
                target,
                file_glob,
                output_mode,
                context,
                limit,
                offset,
                ignore_case,
            ],
            sort_keys=True,
        )
        if state.loop_block(key):
            return _loop_error()
        result = cr.search_files(
            pattern,
            target=target,
            file_glob=file_glob,
            output_mode=output_mode,
            context=context,
            limit=limit,
            offset=offset,
            ignore_case=ignore_case,
        )
        result["indexing"] = _status_word(state)
        return result

    @mcp.tool(annotations=_READ_ONLY)
    def get_file(
        path: str,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
        with_line_numbers: bool = False,
    ) -> dict:
        """Return the exact contents of an INDEXED file, optionally a 1-based line range.

        Pair with search_code/search_files: take a result's path and line range to read
        precise context. Only files that are in the index can be read (so this can't fetch
        arbitrary files like .env). On a miss returns ``{"error": ..., "did_you_mean": [...]}``
        with the closest indexed filenames, rather than failing the call.

        Args:
            path: Path of an indexed file, relative to the workspace root.
            start_line: 1-based first line to return (inclusive).
            end_line: 1-based last line to return (inclusive).
            with_line_numbers: Prefix each line with ``"LINE|"`` for easy referencing.
        """
        try:
            content = cr.get_file(path, start_line, end_line)
        except FileNotFoundError as exc:
            err: dict = {"error": str(exc), "path": path}
            suggestions = cr.suggest_paths(path)
            if suggestions:
                err["did_you_mean"] = suggestions
            return err
        except ValueError as exc:
            return {"error": str(exc), "path": path}
        if with_line_numbers:
            base = start_line or 1
            content = "\n".join(
                f"{base + i}|{line}" for i, line in enumerate(content.split("\n"))
            )
        return {
            "path": path,
            "start_line": start_line,
            "end_line": end_line,
            "content": content,
        }

    @mcp.tool(annotations=_READ_ONLY)
    def index_status() -> dict:
        """Report index coverage, freshness, live progress, and the retrieval configuration.

        ``total_files`` / ``total_chunks`` count rows already committed to the store. During a
        large initial index these stay low for a while (rows commit in batches), so read the
        ``progress`` object for live state instead of assuming the server is stuck:

        - ``progress.state``: ``idle | scanning | indexing | optimizing | ready | failed``
        - ``progress.files_discovered`` / ``files_to_index`` / ``files_indexed`` / ``chunks``
        - ``progress.current_path``, ``progress.elapsed``, ``progress.last_error``

        While ``state`` is ``scanning``/``indexing``, semantic (``search_code``) hits begin to
        appear within seconds as partial results commit; exact keyword/BM25 hits and the final
        ``total_*`` counts settle once ``state`` reaches ``ready``. The legacy
        ``"indexing": "ready" | "in_progress"`` flag is kept for compatibility.
        """
        status = cr.status()
        status["indexing"] = _status_word(state)
        status["progress"] = state.progress.snapshot()
        return status

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
    def reindex(path: Optional[str] = None, full: bool = False) -> dict:
        """Re-index the workspace now (incremental by default).

        Rarely needed — the watcher keeps the index live automatically — but useful right
        after a large checkout or branch switch. Pass ``full=true`` for a clean rebuild.
        Returns the index stats, or ``{"error": ...}`` if an index run is already going.
        Watch ``index_status`` for live progress while this runs.
        """
        if state.indexing:
            return {"error": "An index operation is already in progress"}
        state.indexing = True
        state.progress.begin("scanning")
        try:
            stats = cr.index(path, full=full, live=state.progress)
        except Exception as exc:
            state.progress.finish("failed", str(exc))
            raise
        else:
            state.progress.finish("ready")
            return stats.as_dict()
        finally:
            state.indexing = False

    return mcp


def _warm_up(cr: "CodeRAG") -> None:
    """Load the engine + embedding model once at startup, not on the first query."""
    try:
        cr.warm()
    except Exception:  # pragma: no cover - warm-up is best-effort
        logger.exception("MCP warm-up failed (continuing).")


def run_mcp(
    cr: "CodeRAG",
    *,
    transport: Literal["stdio", "sse", "streamable-http"] = "stdio",
    auto_index: Optional[bool] = None,
    watch: Optional[bool] = None,
) -> None:
    """Run the MCP server: warm up, (background) index, watch, then serve.

    ``transport`` defaults to ``stdio`` — how Claude Code / Codex / Cursor launch servers.
    ``auto_index`` / ``watch`` default to the config (``mcp_auto_index`` / ``mcp_watch``).
    """
    from coderag.watch import watch as watch_loop

    auto_index = cr.config.mcp_auto_index if auto_index is None else auto_index
    do_watch = cr.config.mcp_watch if watch is None else watch

    state = _State()
    mcp = build_mcp(cr, state=state)  # synchronous + cheap — tools are registered now

    _notify(f"starting — workspace: {cr.config.watched_dir}")

    def _bootstrap() -> None:
        """Warm the model and build the initial index — entirely off the serving thread.

        Warm-up downloads/loads the embedding model on first run (can take a minute), so doing
        it here (rather than before ``mcp.run()``) is what lets the server answer ``initialize``
        / ``tools/list`` immediately — the tools are already registered. Clients (Hermes,
        Claude Code, Codex) therefore see the toolset right away instead of timing out behind
        the model download.
        """
        _notify(
            "loading the embedding model (first run downloads it; may take a minute)…"
        )
        _warm_up(cr)
        if not auto_index:
            return
        # search_code works against whatever is already indexed while this runs.
        state.indexing = True
        state.progress.begin("scanning")
        _notify(
            "building the initial index in the background — search works now and "
            "returns more as it finishes (call index_status to check progress)"
        )
        started = time.monotonic()
        try:
            stats = cr.index(live=state.progress)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Initial MCP index failed.")
            state.progress.finish("failed", str(exc))
            _notify("initial index FAILED — results may be incomplete (see logs)")
        else:
            state.progress.finish("ready")
            _notify(
                f"initial index ready: {stats.total_files} files / "
                f"{stats.total_chunks} chunks in {time.monotonic() - started:.0f}s"
            )
        finally:
            state.indexing = False

    threading.Thread(
        target=_bootstrap, name="coderag-mcp-bootstrap", daemon=True
    ).start()

    if do_watch:
        threading.Thread(
            target=watch_loop,
            args=(cr,),
            kwargs={"stop_event": state.stop},
            name="coderag-mcp-watch",
            daemon=True,
        ).start()

    _notify("ready for requests")
    try:
        mcp.run(transport=transport)
    finally:
        state.stop.set()
