"""Tests for query-type detection and adaptive fusion weighting."""

from __future__ import annotations

from coderag.api import CodeRAG
from coderag.retrieval.query_type import fusion_weights, looks_like_identifier
from tests.conftest import write


def test_identifier_queries_detected():
    assert looks_like_identifier("fts_search")
    assert looks_like_identifier("reciprocal_rank_fusion")
    assert looks_like_identifier("HybridSearcher.search")
    assert looks_like_identifier("getUserToken")  # camelCase
    assert looks_like_identifier("authenticate(token)")  # call paren


def test_natural_language_queries_detected():
    assert not looks_like_identifier("where is retry backoff handled")
    assert not looks_like_identifier("how does indexing work")
    assert not looks_like_identifier("the auth flow")  # NL cue word
    assert not looks_like_identifier("user authentication flow")  # 3 plain words
    assert not looks_like_identifier("")


def test_fusion_weights_static_when_adaptive_off(config):
    cfg = config.with_overrides(dense_weight=1.0, lexical_weight=1.0)
    assert fusion_weights("anything at all here", cfg) == (1.0, 1.0)


def test_fusion_weights_tilt_by_query_type(config):
    cfg = config.with_overrides(
        adaptive_fusion=True,
        nl_dense_weight=1.0,
        nl_lexical_weight=0.4,
        code_dense_weight=0.4,
        code_lexical_weight=1.0,
    )
    # Natural language -> dense up.
    assert fusion_weights("where is the token validated", cfg) == (1.0, 0.4)
    # Identifier -> BM25 up.
    assert fusion_weights("validate_token", cfg) == (0.4, 1.0)


def test_default_weights_lean_dense_for_nl_neutral_for_code(config):
    # Validated defaults: NL leans dense; identifiers stay neutral (BM25-up hurt on-repo).
    cfg = config.with_overrides(adaptive_fusion=True)
    assert fusion_weights("how is the index rebuilt", cfg) == (1.0, 0.4)
    assert fusion_weights("rebuild_from_store", cfg) == (1.0, 1.0)


def test_adaptive_search_runs_end_to_end(config):
    repo = config.watched_dir
    repo.mkdir(parents=True, exist_ok=True)
    write(repo / "auth.py", "def validate_token(token):\n    return token\n")
    write(repo / "math_utils.py", "def add_numbers(a, b):\n    return a + b\n")
    cr = CodeRAG(config.with_overrides(adaptive_fusion=True))
    cr.index()
    # Identifier query still retrieves its exact symbol with adaptive weighting on.
    hits = cr.search("validate_token", top_k=3)
    assert any(h.symbol == "validate_token" for h in hits)
