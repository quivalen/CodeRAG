"""Server-rendered web UI for CodeRAG (optional ``[ui]`` extra).

A small FastAPI + Jinja2 app over the :class:`coderag.api.CodeRAG` facade: a search box
with language/kind/path filters, results shown with ``path:line`` citations and similarity
scores, an in-browser file viewer with syntax highlighting (Pygments), a file browser,
index status, a one-click reindex, and an optional streamed LLM answer.

It is **server-rendered and progressively enhanced**: every page works with JavaScript
disabled (plain forms and links), and a tiny first-party ``app.js`` adds answer streaming
and small niceties. There is no CDN or runtime network dependency, so the UI stays as
local-first as the rest of CodeRAG.

Thin by design (see AGENTS.md): all real work is delegated to the facade — no engine logic
lives here. Launched via ``coderag ui`` (which runs uvicorn on this app).

Note: like the HTTP API, this surface can read indexed source. It is meant for local/trusted
use; front it with auth (and TLS) before exposing it beyond localhost.

Note: this module intentionally does NOT ``from __future__ import annotations`` — FastAPI
resolves route type hints via ``get_type_hints`` against the module globals, but the
request/response classes are imported lazily inside ``create_ui_app``; eager (non-stringized)
annotations let them resolve against that local scope instead.
"""

import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from pygments import highlight
from pygments.formatters import HtmlFormatter

from coderag.types import SearchHit

if TYPE_CHECKING:
    from fastapi import FastAPI

    from coderag.api import CodeRAG
    from coderag.config import Config
    from coderag.retrieval.search import HybridSearcher

logger = logging.getLogger(__name__)

_BASE_DIR = Path(__file__).parent
# Pygments themes for code highlighting. Light is the default; the dark theme is
# emitted scoped under [data-theme="dark"] so it follows the UI's theme toggle.
# Chrome colours live in static/app.css.
_PYGMENTS_LIGHT = "default"
_PYGMENTS_DARK = "github-dark"
# Cookie that ties a browser to its (soft) demo-mode answer quota.
_DEMO_COOKIE = "coderag_demo"

# Shown on the empty search page to get people started.
_EXAMPLES: Tuple[str, ...] = (
    "where is retry/backoff handled?",
    "how is the FAISS index persisted?",
    "where are duplicate vectors removed on file change?",
    "how does incremental indexing skip unchanged files?",
    "token validation",
)


# --- rendering helpers (pure; no engine logic) ---


def _lexer(language: Optional[str], filename: Optional[str], code: str) -> Any:
    """Best-effort Pygments lexer: by language name, then filename, then plain text."""
    from pygments.lexers import TextLexer, get_lexer_by_name, get_lexer_for_filename
    from pygments.util import ClassNotFound

    if language:
        try:
            return get_lexer_by_name(language)
        except ClassNotFound:
            pass
    if filename:
        try:
            return get_lexer_for_filename(filename, code)
        except ClassNotFound:
            pass
    return TextLexer()


def _highlight(
    code: str,
    *,
    language: Optional[str] = None,
    filename: Optional[str] = None,
    start_line: int = 1,
    hl_lines: Optional[List[int]] = None,
) -> str:
    """Render ``code`` to highlighted HTML with a line-number gutter.

    ``start_line`` makes the gutter show real file line numbers (so a chunk's numbers
    match its citation); ``hl_lines`` emphasises a 1-based range (used by the file view to
    spotlight the cited lines).
    """
    formatter = HtmlFormatter(
        cssclass="highlight",
        linenos="table",
        linenostart=start_line,
        hl_lines=hl_lines or [],
        lineanchors="L",
        anchorlinenos=bool(hl_lines),
    )
    return highlight(code, _lexer(language, filename, code), formatter)


def _hit_views(hits: List[SearchHit]) -> List[Dict[str, Any]]:
    """Flatten hits into template-friendly dicts (template stays logic-light)."""
    return [
        {
            "location": h.location,
            "path_q": quote(h.path, safe=""),
            "symbol": h.symbol,
            "kind": h.kind,
            "start_line": h.start_line,
            "end_line": h.end_line,
            "similarity": h.similarity,
            "code_html": _highlight(
                h.text, language=h.language, start_line=h.start_line
            ),
        }
        for h in hits
    ]


def _llm_status(config: "Config") -> Tuple[bool, str]:
    """Whether an answer backend is usable, plus a human label — drives the answer UI."""
    provider = config.llm_provider.lower()
    if provider == "openai":
        base_url = config.openai_base_url
        ok = bool(config.openai_api_key or base_url)
        # The "openai" provider is also the client for any OpenAI-compatible server
        # (Ollama, vLLM, LM Studio, …). When a custom base URL is set, it's not OpenAI
        # itself, so don't claim it is — the endpoint URL is shown alongside this label.
        compatible = base_url is not None and "api.openai.com" not in base_url
        name = "OpenAI-compatible" if compatible else "OpenAI"
        return ok, f"{name} · {config.chat_model}"
    if provider == "anthropic":
        return bool(config.anthropic_api_key), f"Anthropic · {config.anthropic_model}"
    return False, provider


# --- search helpers (apply live retrieval settings + filters over the facade) ---


def _searcher_for(cr: "CodeRAG", dense: float, lexical: float) -> "HybridSearcher":
    """The facade's searcher, or an ad-hoc one when weights are tuned live.

    Reuses the already-loaded provider/store so changing weights never reloads the index —
    only the cheap fusion weighting differs.
    """
    if dense == cr.config.dense_weight and lexical == cr.config.lexical_weight:
        return cr.searcher
    from coderag.retrieval.search import HybridSearcher

    cfg = cr.config.with_overrides(dense_weight=dense, lexical_weight=lexical)
    return HybridSearcher(cfg, cr.provider, cr.store)


def _apply_filters(
    hits: List[SearchHit],
    langs: List[str],
    kinds: List[str],
    path: Optional[str],
) -> List[SearchHit]:
    out = hits
    if langs:
        wanted = set(langs)
        out = [h for h in out if h.language in wanted]
    if kinds:
        wanted = set(kinds)
        out = [h for h in out if h.kind in wanted]
    if path:
        needle = path.lower()
        out = [h for h in out if needle in h.path.lower()]
    return out


def _run_search(
    cr: "CodeRAG",
    query: str,
    k: int,
    *,
    dense: float,
    lexical: float,
    langs: List[str],
    kinds: List[str],
    path: Optional[str],
) -> Tuple[List[SearchHit], float, Dict[str, float]]:
    """Search, then post-filter. Fetches extra candidates when filters are active.

    ``search`` has no server-side filtering, so to keep filtered results useful we pull a
    larger candidate set and narrow it down to ``k`` here. Also returns the wall-clock
    retrieval time in milliseconds — timed around the ``.search()`` call only (not
    filtering or highlighting) — plus a per-phase ``timings`` breakdown (embed vs store),
    so the demo UI can show how fast the index answers and where the time goes.
    """
    filtering = bool(langs or kinds or path)
    fetch = max(k, 50) if filtering else k
    timings: Dict[str, float] = {}
    t0 = time.perf_counter()
    hits = _searcher_for(cr, dense, lexical).search(query, fetch, timings=timings)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return _apply_filters(hits, langs, kinds, path)[:k], elapsed_ms, timings


# --- app factory ---


def create_ui_app(cr: "CodeRAG") -> "FastAPI":
    from fastapi import FastAPI, HTTPException, Query, Request
    from fastapi.responses import (
        HTMLResponse,
        RedirectResponse,
        Response,
        StreamingResponse,
    )
    from fastapi.staticfiles import StaticFiles
    from fastapi.templating import Jinja2Templates

    templates = Jinja2Templates(directory=str(_BASE_DIR / "templates"))
    # Public base URL for canonical / Open Graph / sitemap links. Defaults to the hosted
    # demo so the live site gets crawlable SEO tags out of the box; override with
    # CODERAG_PUBLIC_URL, or set it empty to suppress absolute-URL tags on a self-host.
    public_url = (
        os.environ.get("CODERAG_PUBLIC_URL", "https://coderag-ui.neverdecel.com/")
        .strip()
        .rstrip("/")
    )
    templates.env.globals["public_url"] = public_url
    # Light theme is the default cascade; the dark theme overrides it only when the
    # document carries data-theme="dark" (set by the UI's theme toggle / system pref).
    pygments_css = "\n".join(
        (
            HtmlFormatter(style=_PYGMENTS_LIGHT).get_style_defs(".highlight"),
            HtmlFormatter(style=_PYGMENTS_DARK).get_style_defs(
                '[data-theme="dark"] .highlight'
            ),
        )
    )
    # Pygments emits the table-mode line-number helper rules (td.linenos/span.linenos)
    # WITHOUT the theme-scope prefix, so the dark style's gutter background (#0d1117)
    # leaks into light mode. Strip the background from those structural rules and let
    # app.css's `.code .linenos` own the gutter colour in both themes.
    pygments_css = re.sub(
        r"(\.linenos[^{]*\{[^}]*?)background-color:[^;]+;", r"\1", pygments_css
    )
    # Serialize reindexing so concurrent clicks can't race the single-writer store.
    index_lock = threading.Lock()

    # Demo mode: soft, per-browser-session LLM-answer quota. The stateless server
    # gets the session from a cookie; the table is in-memory (a process restart
    # resets quotas — fine for a public demo, pair with an Ollama concurrency cap).
    demo = cr.config.demo_mode
    demo_sessions: Dict[str, Dict[str, Any]] = {}
    demo_lock = threading.Lock()

    def mint_demo_cookie(request: Request) -> Optional[str]:
        """A fresh session token to Set-Cookie for first-time visitors, else None.

        Only checks whether the cookie is *present* — it never reads the client-supplied
        value — so nothing user-controlled can flow into the Set-Cookie header. When a
        cookie is written, its value is always a freshly minted secret.
        """
        if _DEMO_COOKIE in request.cookies:
            return None
        return secrets.token_urlsafe(16)

    def demo_remaining(sid: str) -> int:
        with demo_lock:
            used = demo_sessions.get(sid, {}).get("used", 0)
        return max(0, cr.config.demo_max_answers - used)

    def demo_gate(sid: str, query: str) -> "tuple[bool, str]":
        """Charge one answer per *new* question against the session quota.

        Re-asking the same question doesn't re-charge or re-trigger the cooldown
        (mirrors the Streamlit demo). The limit is soft — a browser that drops its
        cookie starts fresh.
        """
        with demo_lock:
            # Bound memory on a public endpoint: reset the soft table if it balloons.
            if len(demo_sessions) > 50_000:
                demo_sessions.clear()
            s = demo_sessions.setdefault(
                sid, {"used": 0, "last_ts": 0.0, "last_query": None}
            )
            if s["last_query"] == query:
                return True, ""
            if s["used"] >= cr.config.demo_max_answers:
                return False, (
                    f"Demo answer limit reached ({cr.config.demo_max_answers} this "
                    "session). Reload to reset, or self-host CodeRAG. Search stays open."
                )
            wait = cr.config.demo_cooldown_seconds - (time.monotonic() - s["last_ts"])
            if wait > 0:
                return False, f"Please wait {int(wait) + 1}s before the next answer."
            s["used"] += 1
            s["last_ts"] = time.monotonic()
            s["last_query"] = query
            return True, ""

    def apply_demo_cookie(resp: Response, fresh_cookie: Optional[str]) -> None:
        # Only ever writes a freshly-minted token, never client-supplied input.
        if fresh_cookie is not None:
            resp.set_cookie(
                _DEMO_COOKIE,
                fresh_cookie,
                max_age=604800,
                httponly=True,
                samesite="lax",
            )

    app = FastAPI(title="CodeRAG UI", version="1.0.0")
    app.mount(
        "/static", StaticFiles(directory=str(_BASE_DIR / "static")), name="static"
    )

    def base_ctx(request: Request) -> Dict[str, Any]:
        """Context every page needs: index status, answer backend, demo banner."""
        try:
            status: Optional[Dict[str, Any]] = cr.status()
        except Exception as exc:  # noqa: BLE001 - surface a broken index, don't crash
            logger.warning("status() failed: %s", exc)
            status = None
        ok, label = _llm_status(cr.config)
        ctx: Dict[str, Any] = {
            "status": status,
            "llm_ok": ok,
            "llm_label": label,
            "llm_base_url": (status or {}).get("llm_base_url") or "",
            "demo": demo,
        }
        if demo:
            ctx.update(
                {
                    "demo_left": demo_remaining(
                        request.cookies.get(_DEMO_COOKIE) or ""
                    ),
                    "demo_max": cr.config.demo_max_answers,
                    "demo_cooldown": cr.config.demo_cooldown_seconds,
                }
            )
        return ctx

    @app.get("/", response_class=HTMLResponse)
    def home(
        request: Request,
        q: Optional[str] = Query(default=None),
        k: int = Query(default=8, ge=1, le=50),
        path: Optional[str] = Query(default=None),
        dense: float = Query(default=1.0, ge=0.0),
        lexical: float = Query(default=1.0, ge=0.0),
    ) -> Response:
        # Repeated checkbox params (?lang=a&lang=b) are read straight off the request,
        # keeping the typed signature free of mutable-container Query defaults.
        langs = request.query_params.getlist("lang")
        kinds = request.query_params.getlist("kind")
        # Demo mode caps how many results a public visitor can pull.
        k_max = 8 if demo else 50
        k = min(k, k_max)
        ctx = base_ctx(request)
        ctx.update(
            {
                "active": "search",
                "q": q,
                "k": k,
                "k_max": k_max,
                "f_lang": langs,
                "f_kind": kinds,
                "f_path": path,
                "dense": dense,
                "lexical": lexical,
                "languages": cr.store.distinct_languages(),
                "kinds": cr.store.distinct_kinds(),
                "examples": _EXAMPLES,
            }
        )
        if q and q.strip():
            hits, search_ms, timings = _run_search(
                cr,
                q.strip(),
                k,
                dense=dense,
                lexical=lexical,
                langs=langs,
                kinds=kinds,
                path=path,
            )
            ctx["hits"] = _hit_views(hits)
            ctx["search_ms"] = search_ms
            # Split the badge into embedding (model inference) vs store (vector + BM25 +
            # hydrate) so a slow result is attributable — on a busy host the embedding
            # usually dominates, not the LanceDB retrieval.
            ctx["embed_ms"] = timings.get("embed_ms", 0.0)
            ctx["store_ms"] = sum(
                timings.get(key, 0.0)
                for key in ("dense_ms", "lexical_ms", "hydrate_ms", "rerank_ms")
            )
            ctx["answer_qs"] = urlencode({"q": q.strip(), "k": k})
        resp = templates.TemplateResponse(request, "index.html", ctx)
        if demo:
            apply_demo_cookie(resp, mint_demo_cookie(request))
        return resp

    @app.get("/file", response_class=HTMLResponse)
    def file_view(
        request: Request,
        path: str = Query(...),
        start: Optional[int] = Query(default=None, ge=1),
        end: Optional[int] = Query(default=None, ge=1),
    ) -> Response:
        try:
            text = cr.get_file(path)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        hl = list(range(start, (end or start) + 1)) if start else None
        code_html = _highlight(text, filename=path, start_line=1, hl_lines=hl)
        ctx = base_ctx(request)
        ctx.update({"active": "browse", "path": path, "code_html": code_html})
        return templates.TemplateResponse(request, "file.html", ctx)

    @app.get("/browse", response_class=HTMLResponse)
    def browse(request: Request, path: Optional[str] = Query(default=None)) -> Response:
        files = sorted(cr.store.all_file_paths())
        if path:
            needle = path.lower()
            files = [f for f in files if needle in f.lower()]
        ctx = base_ctx(request)
        ctx.update({"active": "browse", "files": files, "f_path": path})
        return templates.TemplateResponse(request, "browse.html", ctx)

    @app.get("/status", response_class=HTMLResponse)
    def status_page(
        request: Request, flash: Optional[str] = Query(default=None)
    ) -> Response:
        ctx = base_ctx(request)
        status = ctx["status"] or {}
        ctx.update(
            {
                "active": "status",
                "flash": flash,
                "status_items": list(status.items()),
            }
        )
        return templates.TemplateResponse(request, "status.html", ctx)

    @app.get("/answer")
    def answer(
        request: Request,
        q: str = Query(...),
        k: int = Query(default=8, ge=1, le=50),
    ) -> Response:
        from coderag.llm import stream_answer

        fresh_cookie: Optional[str] = None
        if demo:
            fresh_cookie = mint_demo_cookie(request)
            # New visitor → charge under the freshly minted id; returning visitor →
            # under their existing cookie (read only as the quota key, never re-set).
            sid = fresh_cookie or request.cookies.get(_DEMO_COOKIE) or ""
            ok, msg = demo_gate(sid, q)
            if not ok:
                blocked = Response(msg, media_type="text/plain; charset=utf-8")
                apply_demo_cookie(blocked, fresh_cookie)
                return blocked
            k = min(k, 8)

        def gen() -> Any:
            try:
                yield from stream_answer(cr, q, k)
            except RuntimeError as exc:
                # Log the detail server-side; show the user a static, safe notice
                # rather than echoing exception text into the response.
                logger.info("LLM answer unavailable: %s", exc)
                yield (
                    "[LLM answer unavailable — no answer backend is configured. "
                    "Set OPENAI_API_KEY / OPENAI_BASE_URL or ANTHROPIC_API_KEY.]"
                )

        resp = StreamingResponse(gen(), media_type="text/plain; charset=utf-8")
        apply_demo_cookie(resp, fresh_cookie)
        return resp

    @app.post("/reindex")
    def reindex() -> RedirectResponse:
        if demo:
            # Reindex is an admin action — disabled on the public demo.
            msg = "Reindex is disabled in demo mode."
            return RedirectResponse("/status?flash=" + quote(msg), status_code=303)
        if not index_lock.acquire(blocking=False):
            msg = "Reindex already in progress."
            return RedirectResponse("/status?flash=" + quote(msg), status_code=303)
        try:
            stats = cr.index()
        finally:
            index_lock.release()
        msg = (
            f"Reindexed: {stats.files_indexed} file(s) updated, "
            f"{stats.total_chunks} chunks total."
        )
        return RedirectResponse("/status?flash=" + quote(msg), status_code=303)

    @app.get("/assets/pygments.css")
    def pygments_stylesheet() -> Response:
        return Response(pygments_css, media_type="text/css")

    @app.get("/healthz")
    def healthz() -> Dict[str, str]:
        """Liveness/readiness probe target (container HEALTHCHECK, k8s probes)."""
        return {"status": "ok"}

    @app.get("/robots.txt")
    def robots() -> Response:
        """Allow crawlers (search + AI answer engines) and point at the sitemap."""
        lines = ["User-agent: *", "Allow: /"]
        if public_url:
            lines.append(f"Sitemap: {public_url}/sitemap.xml")
        return Response("\n".join(lines) + "\n", media_type="text/plain")

    @app.get("/sitemap.xml")
    def sitemap() -> Response:
        """Minimal sitemap of the public pages (omitted when no public URL is set)."""
        if not public_url:
            return Response(status_code=404)
        urls = "".join(
            f"<url><loc>{public_url}{path}</loc></url>"
            for path in ("/", "/browse", "/status")
        )
        body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{urls}</urlset>"
        )
        return Response(body, media_type="application/xml")

    @app.get("/llms.txt")
    def llms_txt() -> Response:
        """AI-tool-friendly project summary (the emerging llms.txt convention)."""
        body = (
            "# CodeRAG\n\n"
            "> Standalone, local-first semantic code-search engine for large and "
            "custom codebases. It indexes a whole codebase into a hybrid (vector + "
            "keyword) search index and returns the exact functions, classes, and "
            "files that matter — ranked by meaning, not just string match — with "
            "`path:line` citations. Runs entirely on your machine with no API key.\n\n"
            "## Key features\n\n"
            "- Hybrid retrieval: dense vector search + BM25 keyword search fused with "
            "Reciprocal Rank Fusion, plus an optional local cross-encoder reranker.\n"
            "- Symbol-aware chunking of functions/classes/methods (Python `ast`; "
            "JS/TS/Go/Rust/Java via tree-sitter).\n"
            "- Local-first and zero-key by default (fastembed ONNX); optional "
            "self-hosted, OpenAI, and Anthropic backends.\n"
            "- Incremental, content-hashed indexing kept live by a file watcher.\n"
            "- Five surfaces over one engine: CLI, Python library, HTTP/REST API, "
            "web UI, and an MCP server for AI coding agents (Claude Code, Codex, "
            "Cursor).\n\n"
            "## Links\n\n"
            "- Live demo: https://coderag-ui.neverdecel.com/\n"
            "- Source & docs: https://github.com/Neverdecel/CodeRAG\n"
            "- README: https://github.com/Neverdecel/CodeRAG#readme\n"
        )
        return Response(body, media_type="text/plain")

    return app


def run_ui(cr: "CodeRAG", host: str = "127.0.0.1", port: int = 8501) -> None:
    import uvicorn

    # Warm the index, provider, AND embedding model so the first request — and the demo's
    # search-speed badge — reflect warm performance, not the one-off lazy model load.
    try:
        cr.warm()
    except Exception:  # pragma: no cover - warm-up is best-effort
        logger.exception("UI warm-up failed (continuing).")
    uvicorn.run(create_ui_app(cr), host=host, port=port)
