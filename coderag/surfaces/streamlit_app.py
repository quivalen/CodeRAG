"""Streamlit UI for CodeRAG (optional ``[ui]`` extra).

Search box + retrieved chunks shown with ``path:line`` citations and similarity scores, an
optional streamed LLM answer, and a sidebar with index status and a reindex button. Launch
via ``coderag ui`` (which runs ``streamlit run`` on this file).
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import streamlit as st

from coderag.api import CodeRAG
from coderag.config import Config


def _demo_answer_check(cfg: Config, query: str) -> tuple[bool, str]:
    """Gate LLM answers in demo mode. Returns (generate, message).

    Charges one answer against the per-session quota only for a *new* question —
    Streamlit reruns the whole script on every widget change, so re-renders of the
    same query must not burn the quota or re-trigger the cooldown. The limit is soft
    (browser-session state); pair with an Ollama concurrency cap for a hard GPU cap.
    """
    ss = st.session_state
    if ss.get("demo_last_query") == query:
        return True, ""  # same question re-rendering — don't re-charge
    used = ss.get("demo_used", 0)
    if used >= cfg.demo_max_answers:
        return False, (
            f"🧪 Demo answer limit reached ({cfg.demo_max_answers} this session). "
            "Reload to reset, or self-host CodeRAG for unlimited use. Search stays open."
        )
    wait = cfg.demo_cooldown_seconds - (time.monotonic() - ss.get("demo_last_ts", 0.0))
    if wait > 0:
        return (
            False,
            f"🧪 Please wait {int(wait) + 1}s before the next answer (demo mode).",
        )
    ss["demo_used"] = used + 1
    ss["demo_last_ts"] = time.monotonic()
    ss["demo_last_query"] = query
    return True, ""


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--watched-dir")
    parser.add_argument("--store-dir")
    args, _ = parser.parse_known_args()
    return args


@st.cache_resource
def get_engine(watched_dir: str | None, store_dir: str | None) -> CodeRAG:
    overrides: dict = {}
    if watched_dir:
        overrides["watched_dir"] = Path(watched_dir)
    if store_dir:
        overrides["store_dir"] = Path(store_dir)
    return CodeRAG(Config.from_env(**overrides))


def main() -> None:
    args = _parse_args()
    st.set_page_config(page_title="CodeRAG", page_icon="🔎", layout="wide")
    st.title("🔎 CodeRAG")
    st.caption("Local-first semantic search over your codebase.")

    cr = get_engine(args.watched_dir, args.store_dir)

    demo = cr.config.demo_mode
    if demo:
        left = max(0, cr.config.demo_max_answers - st.session_state.get("demo_used", 0))
        st.info(
            f"🧪 **Demo mode** — {left}/{cr.config.demo_max_answers} AI answers left this "
            f"session ({cr.config.demo_cooldown_seconds}s between). Search is unlimited."
        )

    with st.sidebar:
        st.header("Index")
        try:
            status = cr.status()
            st.metric("Files", status["total_files"])
            st.metric("Chunks", status["total_chunks"])
            st.write(f"**Embedding:** `{status['model']}`")
            st.write(f"**Index:** `{status['index_type']}`")
            answer_model = status.get("chat_model") or "—"
            st.write(
                f"**Answer:** `{status.get('llm_provider', '?')}` · `{answer_model}`"
            )
            if status.get("llm_base_url"):
                st.write(f"**LLM endpoint:** `{status['llm_base_url']}`")
            st.write(f"**Root:** `{status['watched_dir']}`")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Could not read index: {exc}")
        # Reindex is an admin action — hide it in the public demo.
        if not demo and st.button("🔄 Reindex"):
            with st.spinner("Reindexing..."):
                stats = cr.index()
            st.success(
                f"+{stats.files_indexed} files, {stats.total_chunks} chunks total."
            )
        want_answer = st.toggle("Generate LLM answer", value=False)
        max_results = 8 if demo else 20
        top_k = st.slider(
            "Results", min_value=1, max_value=max_results, value=min(8, max_results)
        )

    query = st.text_input("Search", placeholder="e.g. where is retry/backoff handled?")
    if not query:
        return

    hits = cr.search(query, top_k=top_k)
    if not hits:
        st.warning(
            "No results. Have you indexed this codebase? Use the Reindex button."
        )
        return

    if want_answer:
        generate, msg = _demo_answer_check(cr.config, query) if demo else (True, "")
        st.subheader("Answer")
        if not generate:
            st.warning(msg)
        else:
            from coderag.llm import stream_answer

            try:
                st.write_stream(stream_answer(cr, query, top_k))
            except Exception as exc:  # noqa: BLE001 - never let an answer error crash the page
                st.info(f"LLM answer unavailable: {exc}")

    st.subheader(f"{len(hits)} results")
    for hit in hits:
        title = f"`{hit.location}`"
        if hit.symbol:
            title += f" — **{hit.symbol}** ({hit.kind})"
        title += f"  ·  sim {hit.similarity:.2f}"
        with st.expander(title, expanded=False):
            st.code(hit.text, language=hit.language)


main()
