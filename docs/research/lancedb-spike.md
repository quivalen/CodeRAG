# LanceDB spike: can a dedicated embedded vector DB replace SQLite + FAISS?

**Status:** ✅ **adopted** — CodeRAG now uses a single embedded LanceDB store
(`coderag/store/lance_store.py`); the SQLite store + FAISS index were removed. This document
is kept as the record of the investigation that led to that decision. The bake-off scripts
referenced below (`scripts/bench_lance.py`, `scripts/eval_lance.py`) were removed once the
migration landed; `scripts/bench_store.py` and `coderag eval` benchmark the live store.

**Date:** 2026-06.

## Question

CodeRAG today stores everything in **SQLite** (chunk metadata + text + BM25 via FTS5 + the
vectors as BLOBs) and keeps a separate **FAISS** index for ANN. Could a single dedicated,
embedded, open-source vector DB be faster/better and simpler — replacing *both*?

Constraint (fixed): the store must stay **embedded / zero-process** (CodeRAG ships via pipx
and runs as an MCP stdio server; a separate DB server is out).

## Candidates (mid-2026)

| Engine | Embedded | License | Scale | Vec + BM25 in one store | Verdict |
|---|---|---|---|---|---|
| **LanceDB** 0.33 | ✅ wheels, no server | Apache-2.0 | millions+ | ✅ ANN + BM25 + hybrid | **spiked** |
| sqlite-vec | ✅ (ext) | Apache/MIT | ~100K (brute-force) | vec only; keeps SQLite | ✗ scale / not a replacement |
| Qdrant | ⚠ local ≤20K / server | Apache-2.0 | millions (server) | ✅ (server) | ✗ not embedded |
| DuckDB VSS | ✅ | MIT | HNSW persistence *experimental* | + FTS ext | ✗ durability |
| Chroma | ✅ | Apache-2.0 | — | built on SQLite + hnswlib | ✗ not a replacement |

LanceDB is the only embedded, OSS engine that scales to millions and unifies vector ANN +
BM25 + metadata/filtering in one store.

## Method

`coderag/store/lance_store.py` implements a self-contained LanceDB store (buffered/batched
writes, cosine vector search, Tantivy BM25, and CodeRAG's own RRF fusion so retrieval is
comparable to `HybridSearcher`, not to LanceDB's built-in hybrid). Two offline harnesses
drive the comparison with the **same chunker and embedding provider**, isolating the
storage/retrieval layer:

- `scripts/bench_lance.py` — index throughput, on-disk size, query latency.
- `scripts/eval_lance.py` — retrieval quality via the existing eval harness.

## Results — throughput (synthetic corpus, `fake` provider, so it measures the *store*, not the model)

| corpus | backend | index time | on-disk | query (hybrid) |
|---|---|---|---|---|
| 6k files / 48k chunks | sqlite+faiss | 9.6 s | 19 MB | 8.7 ms |
| 6k files / 48k chunks | **lancedb** | **3.6 s** | **7.7 MB** | 19 ms |
| 20k files / 160k chunks | sqlite+faiss | 34.7 s | 55 MB | 24.7 ms |
| 20k files / 160k chunks | **lancedb** | **11.3 s** | **25.8 MB** | 30 ms |

- **Index throughput: LanceDB ~3× faster, and the lead grows with scale** — its columnar
  bulk write + single BM25 index build beats SQLite's per-file transactions plus per-chunk
  FAISS adds.
- **Disk: ~2× smaller.**
- **Query latency: comparable** (within ~1.2–2× at these sizes). NOTE: measured with a tiny
  16-dim fake embedding and **no ANN index** built on either side at <50k, so this is *not*
  representative of the million-vector / 384-dim regime — see open questions.
- **Critical fairness lesson:** per-file `add()` to LanceDB is pathological (120 s and
  1.7 GB at 6k files — fragment/version bloat). Writes **must** be batched; with buffering
  the numbers above hold. A production integration must batch writes + call `optimize()`.

## Results — quality

Blocked in this environment: the embedding model download (`huggingface.co`) is not in the
network allowlist, so a real-embedding eval could not be run here. The pipeline is wired and
runs end-to-end (`eval_lance.py`); with random `fake` vectors the two backends are
neck-and-neck (BM25-dominated), a *hint* that LanceDB's Tantivy BM25 is in the same ballpark
as FTS5 — but **this must be confirmed with real embeddings** before any adoption:

```
pip install 'coderag[lance]'
# on a host where the embedding model is reachable (or pre-cached):
python scripts/eval_lance.py --repo . \
    --dataset coderag/eval/datasets/coderag_self.jsonl --level file
python scripts/eval_lance.py --repo /path/to/bigger/repo \
    --dataset <symbol-dataset>.jsonl --level symbol
```

Adoption gate: LanceDB must be **≥ parity** on recall@k / nDCG / MRR at both file and
symbol level.

## Open questions (before committing to a migration)

1. **Quality parity** with real embeddings (the gate above) — Tantivy BM25 tokenization
   differs from FTS5; verify identifier/code queries don't regress.
2. **Million-vector query latency** with proper ANN indexes (FAISS IVF vs LanceDB
   IVF-PQ/HNSW) and real 384-dim vectors — the regime the throughput bench could not probe.
3. **Incremental freshness:** OSS LanceDB index maintenance is manual (`optimize()`); the
   watcher path needs a sensible cadence (unindexed rows are flat-scanned until optimized).
4. **Dependency weight / wheels:** `lancedb` + `pyarrow` across Python 3.11–3.13 and
   Linux/macOS-arm/Windows (no macOS-Intel wheel) vs. dropping `faiss-cpu`.

## Recommendation

The spike **strengthens** the case: LanceDB indexes markedly faster, uses less disk, keeps
latency competitive, and collapses two subsystems (SQLite store + FAISS + the hand-rolled
consistency/IVF code) into one. It is the right embedded candidate. But adoption should
remain **gated on the real-embedding quality eval and a million-scale latency check** — both
runnable with the harnesses here once the model is available. Because the index is a
rebuildable cache of the source tree, the migration stays low-risk and reversible.

Next step if green: extract a shared `Store` interface and implement `LanceStore` against it
(replacing `vector_index.py` + the FTS5 schema), then drop `faiss-cpu`.
