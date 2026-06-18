"""Hybrid searcher: dense + lexical retrieval fused with RRF, hydrated from the store."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Dict, List, Optional

from coderag.config import Config
from coderag.embeddings import EmbeddingProvider
from coderag.retrieval.fusion import reciprocal_rank_fusion
from coderag.retrieval.graph import neighbor_ids
from coderag.retrieval.query_type import fusion_weights
from coderag.store.sqlite_store import SQLiteStore
from coderag.store.vector_index import FaissVectorIndex
from coderag.types import SearchHit

if TYPE_CHECKING:
    from coderag.retrieval.rerank import Reranker

logger = logging.getLogger(__name__)


class HybridSearcher:
    def __init__(
        self,
        config: Config,
        provider: EmbeddingProvider,
        store: SQLiteStore,
        vectors: FaissVectorIndex,
        reranker: Optional["Reranker"] = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.store = store
        self.vectors = vectors
        self.reranker = reranker

    def search(self, query: str, top_k: int) -> List[SearchHit]:
        if not query or not query.strip():
            return []

        # When reranking, pull a deeper candidate pool to rerank, then trim to top_k.
        pool = top_k
        if self.reranker is not None:
            pool = max(self.config.rerank_candidates, top_k)
        fetch_k = max(self.config.fetch_k, pool)

        # Dense retrieval.
        qvec = self.provider.embed_query(query)
        dense_ids, dense_scores = self.vectors.search(qvec, fetch_k)
        similarity: Dict[int, float] = {
            int(i): float(max(0.0, min(1.0, s)))
            for i, s in zip(dense_ids, dense_scores, strict=False)
        }
        dense_ranked = [int(i) for i in dense_ids]

        # Lexical retrieval (BM25 over FTS5).
        lexical_ranked = [cid for cid, _ in self.store.fts_search(query, fetch_k)]

        # Fuse, then trim to the candidate pool (top_k, or deeper when reranking).
        # Weights may adapt to the query type (dense-up for NL, BM25-up for identifiers).
        dense_w, lexical_w = fusion_weights(query, self.config)
        ranked_lists: List[List[int]] = [dense_ranked, lexical_ranked]
        weights: List[float] = [dense_w, lexical_w]

        # Optionally enrich the pool with 1-hop call-graph neighbors of the top hits
        # (definitions of what a seed calls — its callees). Fused in as a third,
        # down-weighted list so it adds recall without overpowering the direct signal.
        if self.config.graph_expansion:
            neighbors = self._graph_neighbors(
                dense_ranked, lexical_ranked, dense_w, lexical_w
            )
            if neighbors:
                ranked_lists.append(neighbors)
                weights.append(self.config.graph_weight)

        fused = reciprocal_rank_fusion(
            ranked_lists,
            k=self.config.rrf_k,
            weights=weights,
        )[:pool]
        if not fused:
            return []

        ids = [cid for cid, _ in fused]
        rows = self.store.hydrate(ids)

        hits: List[SearchHit] = []
        for cid, score in fused:
            row = rows.get(cid)
            if row is None:
                continue
            hits.append(
                SearchHit(
                    chunk_id=cid,
                    path=row["path"],
                    symbol=row["symbol"],
                    kind=row["kind"],
                    language=row["language"],
                    start_line=int(row["start_line"]),
                    end_line=int(row["end_line"]),
                    text=row["text"],
                    score=float(score),
                    similarity=similarity.get(cid, 0.0),
                )
            )

        if self.reranker is not None:
            hits = self._rerank(query, hits)
        return hits[:top_k]

    def _graph_neighbors(
        self,
        dense_ranked: List[int],
        lexical_ranked: List[int],
        dense_w: float,
        lexical_w: float,
    ) -> List[int]:
        """1-hop call-graph neighbors of the current top hits, ranked best-first.

        Fuses dense+lexical once to pick stable seeds, then resolves the callees named in
        each seed's text to their definitions (see ``retrieval.graph``).
        """
        seeds = reciprocal_rank_fusion(
            [dense_ranked, lexical_ranked],
            k=self.config.rrf_k,
            weights=[dense_w, lexical_w],
        )
        seed_ids = [cid for cid, _ in seeds[: self.config.graph_seeds]]
        if not seed_ids:
            return []
        rows = self.store.hydrate(seed_ids)
        seed_texts = {
            cid: (rows[cid]["text"] if cid in rows else "") for cid in seed_ids
        }
        return neighbor_ids(
            self.store,
            seed_ids,
            seed_texts,
            per_seed=self.config.graph_neighbors,
            max_seeds=self.config.graph_seeds,
        )

    def _rerank(self, query: str, hits: List[SearchHit]) -> List[SearchHit]:
        """Re-score candidates jointly with the query and sort by the new score.

        The cross-encoder score replaces ``score`` (the relative ranking signal) so order
        and score agree; ``similarity`` keeps the dense cosine for display.
        """
        if not hits or self.reranker is None:
            return hits
        scores = self.reranker.rerank(query, [h.text for h in hits])
        for hit, s in zip(hits, scores, strict=False):
            hit.score = float(s)
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits
