"""Query-type detection for adaptive fusion weighting.

Symbol-level evaluation showed that a fixed 1:1 dense/BM25 fusion is a compromise, not an
optimum: on natural-language "where is X handled" queries the dense retriever is much
stronger and equal-weight RRF *drags it down* with weak BM25, while on exact-identifier
queries (``fts_search``, ``HybridSearcher.search``) the opposite holds. Routing the fusion
weights by query type recovers most of that gap with a cheap, local heuristic.

``looks_like_identifier`` is deliberately conservative: it only calls a query "code" when it
is short *and* either a lone token or visibly code-shaped (snake_case, dotted path,
camelCase, a call paren), and never when it contains natural-language cue words.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Tuple

if TYPE_CHECKING:
    from coderag.config import Config

# Words that mark a query as natural language even if it's short.
_NL_CUES = frozenset(
    {
        "where",
        "how",
        "what",
        "why",
        "when",
        "which",
        "who",
        "is",
        "are",
        "was",
        "were",
        "does",
        "do",
        "did",
        "can",
        "the",
        "a",
        "an",
        "to",
        "of",
        "in",
        "for",
        "on",
        "and",
        "or",
        "with",
    }
)

_CAMEL = re.compile(r"[a-z][A-Z]")
_DOTTED = re.compile(r"[A-Za-z0-9_]\.[A-Za-z0-9_]")


def looks_like_identifier(query: str) -> bool:
    """True if ``query`` reads like an exact code/symbol lookup rather than prose."""
    q = query.strip()
    if not q:
        return False
    tokens = q.split()
    if len(tokens) >= 4:
        return False  # multi-word -> natural language
    if {t.lower().strip("?.,:") for t in tokens} & _NL_CUES:
        return False  # contains a natural-language cue word
    code_shaped = (
        "_" in q
        or "(" in q
        or _CAMEL.search(q) is not None
        or _DOTTED.search(q) is not None
    )
    if len(tokens) == 1:
        return True  # a lone token is treated as a literal-term lookup
    return code_shaped  # 2-3 tokens only count as code when visibly code-shaped


def fusion_weights(query: str, config: "Config") -> Tuple[float, float]:
    """Return ``(dense_weight, lexical_weight)`` for ``query``.

    Without adaptive fusion this is just the configured static pair. With it on, weights tilt
    toward dense for natural-language queries and toward BM25 for identifier-like queries.
    """
    if not config.adaptive_fusion:
        return config.dense_weight, config.lexical_weight
    if looks_like_identifier(query):
        return config.code_dense_weight, config.code_lexical_weight
    return config.nl_dense_weight, config.nl_lexical_weight
