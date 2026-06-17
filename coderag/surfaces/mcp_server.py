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
to actually run it. The four tools route entirely through existing facade methods.

Note: this module intentionally does NOT use ``from __future__ import annotations`` — the
MCP SDK introspects the tools' real type hints to generate their input/output schemas.
"""

import logging
import threading
from typing import TYPE_CHECKING, List, Literal, Optional

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP

    from coderag.api import CodeRAG
    from coderag.types import SearchHit

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "CodeRAG indexes this workspace for fast semantic + keyword search. Prefer the "
    "search_code tool over grep/glob/read loops to find code or text by meaning or by "
    "identifier — it returns ranked results with exact path:line locations in one call. "
    "Then use get_file to read a precise range. Call index_status to check freshness."
)


class _State:
    """Mutable server state shared between the tools and the background threads."""

    def __init__(self) -> None:
        self.indexing = False  # True while the initial/manual index runs
        self.stop = threading.Event()  # set on shutdown to stop the watcher thread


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


def build_mcp(cr: "CodeRAG", *, state: Optional[_State] = None) -> "FastMCP":
    """Build the FastMCP server with CodeRAG's tools wired to the facade.

    Pure construction (no indexing, no transport), so tests can drive the tools in-memory.
    """
    from mcp.server.fastmcp import FastMCP

    state = state or _State()
    snippet_lines = cr.config.mcp_snippet_lines
    mcp = FastMCP("coderag", instructions=_INSTRUCTIONS)

    @mcp.tool()
    def search_code(
        query: str,
        top_k: int = 8,
        language: Optional[str] = None,
        path_prefix: Optional[str] = None,
        kind: Optional[str] = None,
        full_text: bool = False,
    ) -> dict:
        """Search the indexed workspace by meaning AND keyword (hybrid retrieval).

        Use this INSTEAD of grep/glob/read loops to locate code or text: one fast call
        returns the most relevant chunks with exact ``path:start-end`` locations. Works for
        conceptual questions ("where is retry/backoff handled?") and exact identifiers
        alike. Snippets are truncated by default to stay token-cheap — pass
        ``full_text=true`` for the whole chunk, or call ``get_file`` for a precise range.

        Args:
            query: Natural-language question, or a code snippet/identifier to find.
            top_k: Maximum number of results to return (default 8).
            language: Restrict to one language tag (e.g. "python", "typescript").
            path_prefix: Restrict to paths starting with this prefix (e.g. "src/").
            kind: Restrict to a chunk kind ("function", "class", "method", "window").
            full_text: Return each chunk's full text instead of a truncated snippet.
        """
        if language or path_prefix or kind:
            # The searcher can't filter, so pull a deeper pool and filter post-hoc.
            pool = max(top_k * 5, cr.config.fetch_k)
            hits = _filter_hits(
                cr.search(query, top_k=pool),
                language=language,
                path_prefix=path_prefix,
                kind=kind,
            )[:top_k]
        else:
            hits = cr.search(query, top_k=top_k)
        return {
            "query": query,
            "count": len(hits),
            "indexing": _status_word(state),
            "results": [_format_hit(h, snippet_lines, full_text) for h in hits],
        }

    @mcp.tool()
    def get_file(
        path: str,
        start_line: Optional[int] = None,
        end_line: Optional[int] = None,
    ) -> dict:
        """Return the exact contents of an INDEXED file, optionally a 1-based line range.

        Pair with search_code: take a result's path and line range to read precise context.
        Only files that are in the index can be read (so this can't fetch arbitrary files
        like .env). Returns ``{"error": ...}`` if the path isn't indexed or escapes the
        workspace root, rather than failing the call.
        """
        try:
            content = cr.get_file(path, start_line, end_line)
        except (ValueError, FileNotFoundError) as exc:
            return {"error": str(exc), "path": path}
        return {
            "path": path,
            "start_line": start_line,
            "end_line": end_line,
            "content": content,
        }

    @mcp.tool()
    def index_status() -> dict:
        """Report index coverage, freshness, and the active retrieval configuration.

        Includes total_files / total_chunks, the embedding model, whether the reranker is
        enabled, and ``"indexing": "ready" | "in_progress"`` so you can tell whether the
        initial background index has finished. If results look thin, the index may still be
        warming up — check here.
        """
        status = cr.status()
        status["indexing"] = _status_word(state)
        return status

    @mcp.tool()
    def reindex(path: Optional[str] = None, full: bool = False) -> dict:
        """Re-index the workspace now (incremental by default).

        Rarely needed — the watcher keeps the index live automatically — but useful right
        after a large checkout or branch switch. Pass ``full=true`` for a clean rebuild.
        Returns the index stats, or ``{"error": ...}`` if an index run is already going.
        """
        if state.indexing:
            return {"error": "An index operation is already in progress"}
        state.indexing = True
        try:
            stats = cr.index(path, full=full)
        finally:
            state.indexing = False
        return stats.as_dict()

    return mcp


def _warm_up(cr: "CodeRAG") -> None:
    """Load the engine + embedding model once at startup, not on the first query."""
    try:
        cr.status()  # builds provider/store/vectors
        cr.provider.embed_query("warm up")  # loads the model and JITs the query path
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
    mcp = build_mcp(cr, state=state)

    _warm_up(cr)

    if auto_index:
        # Index on a background thread so stdio is responsive immediately; search_code
        # works against whatever is already indexed while this runs.
        state.indexing = True

        def _initial_index() -> None:
            try:
                cr.index()
            except Exception:  # pragma: no cover - defensive
                logger.exception("Initial MCP index failed.")
            finally:
                state.indexing = False

        threading.Thread(
            target=_initial_index, name="coderag-mcp-index", daemon=True
        ).start()

    if do_watch:
        threading.Thread(
            target=watch_loop,
            args=(cr,),
            kwargs={"stop_event": state.stop},
            name="coderag-mcp-watch",
            daemon=True,
        ).start()

    try:
        mcp.run(transport=transport)
    finally:
        state.stop.set()
