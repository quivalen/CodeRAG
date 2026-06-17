# Retrieval eval harness

A small, offline harness for measuring **retrieval quality** — "did we surface the right
file/symbol for this query?" — so accuracy claims are provable and regressions are caught.
It implements move #0 of [the code-retrieval strategy](research/code-retrieval-strategy.md):
nothing else in that plan (a better embedder, a reranker, fusion tuning) is worth shipping
until we can measure it.

## Metrics

Standard localization metrics, matching the SWE-bench / Agentless / SweRank and CoIR /
CodeSearchNet conventions:

- **recall@k** — fraction of relevant items found in the top k.
- **hit@k** (Acc@k) — 1 if *any* relevant item is in the top k.
- **MRR** — reciprocal rank of the first relevant item.
- **nDCG@k** — rank-discounted gain (binary relevance).

Scored at **file** level (default) or **symbol** level (`--level symbol`).

## Quick start

```bash
# 1. Mine a dataset from the repo's own git history (no network, no LLM):
#    query = commit subject, ground truth = files that commit changed (and still exist).
coderag eval --build --dataset coderag-eval.jsonl

# 2. Score the current hybrid retriever:
coderag eval --dataset coderag-eval.jsonl

# 3. Contrast dense-only vs BM25-only vs hybrid on one index:
coderag eval --dataset coderag-eval.jsonl --compare

# 4. Add the optional two-stage cross-encoder reranker (adds a hybrid+rerank row):
coderag eval --dataset coderag-eval.jsonl --compare --rerank
```

Reranking is opt-in at search time too: set `CODERAG_RERANK=1` (model via
`CODERAG_RERANK_MODEL`, pool depth via `CODERAG_RERANK_CANDIDATES`) and every `coderag
search` / API / UI query runs two-stage retrieve-then-rerank.

```
mode    n   MRR    R@1    R@5    R@10   nDCG@1  nDCG@5  nDCG@10  Hit@1  Hit@5  Hit@10
------  --  -----  -----  -----  -----  ------  ------  -------  -----  -----  ------
dense   …
bm25    …
hybrid  …
```

Add `--json` for machine-readable output, `--ks 1,3,5,10` to change cutoffs, and
`--level symbol` for function/class-level localization (needs `relevant_symbols` in the
dataset). The usual `--watched-dir` / `--store-dir` / `--provider` / `--model` flags apply.

> The default `fake` provider is for tests only — its vectors are random, so dense looks
> near-zero. Run real evals against `fastembed` (the local default) or whatever model you're
> evaluating, e.g. `coderag eval --dataset … --compare --model BAAI/bge-small-en-v1.5` then
> again with a candidate like CodeRankEmbed to measure the lift.

## Measured results (this repo)

Move #1 experiment — current default vs a code-specific model — run with
`scripts/bench_embedders.py` on the curated dataset
(`coderag/eval/datasets/coderag_self.jsonl`, 24 natural-language → file cases, 90 files /
553 chunks):

```
mode                                   n   MRR    R@1    R@5    R@10   nDCG@10  Hit@10
bge-small-en-v1.5 · dense              24  0.784  0.604  0.938  1.000  0.831    1.000
bge-small-en-v1.5 · bm25               24  0.751  0.604  0.854  1.000  0.802    1.000
bge-small-en-v1.5 · hybrid             24  0.822  0.688  1.000  1.000  0.860    1.000
jina-embeddings-v2-base-code · dense   24  0.759  0.583  0.938  0.979  0.810    1.000
jina-embeddings-v2-base-code · bm25    24  0.751  0.604  0.854  1.000  0.802    1.000
jina-embeddings-v2-base-code · hybrid  24  0.835  0.729  0.938  0.958  0.858    0.958
```

Two findings, one expected and one cautionary:

1. **Hybrid beats either modality alone, for both models** (bge hybrid MRR 0.822 > dense
   0.784 > bm25 0.751; jina hybrid 0.835 > dense 0.759 > bm25 0.751). This is the core
   thesis — fusion is the differentiator vs pure-grep agents and single-modality embedding
   tools. The identical BM25 rows across models are a sanity check that the harness isolates
   the embedding variable correctly.
2. **The code-specific model did *not* clearly beat bge-small here.** jina-code's hybrid is
   marginally ahead on MRR/R@1 but behind on R@5/R@10/Hit@10. The reason is saturation: on a
   90-file repo with lexical-rich NL queries, bge-small already hits Hit@10 = 1.0 and
   R@5 ≈ 1.0 — there's no recall headroom for a better model to capture. The large published
   CoIR gap (bge ~45.8 vs code models ~60) is measured on big, hard, cross-language corpora
   and **does not transfer** to a small single-repo file-localization task.

**Takeaways:** (a) don't flip the default to a 10×-larger model on this evidence — keep
bge-small, offer code models as an option (`coderag eval --list-models`); (b) discriminating
embedders needs a **larger/harder benchmark** (a big external repo, or harder
cross-file/conceptual queries with less lexical leakage); (c) the remaining headroom is at
**rank 1** (R@1 ≈ 0.6–0.73), which is exactly what a cross-encoder reranker (strategy move
#2) targets. This is the harness doing its job: it stopped a plausible-sounding upgrade that
the data doesn't support.

### Reranker experiment (move #2)

Adding the optional cross-encoder reranker (`--rerank`, default
`Xenova/ms-marco-MiniLM-L-12-v2`) on the same 24-case dataset:

```
mode                               MRR    R@1    R@5    R@10   nDCG@10  Hit@10
bge-small-en-v1.5 · dense          0.805  0.646  0.938  1.000  0.845    1.000
bge-small-en-v1.5 · bm25           0.747  0.604  0.812  1.000  0.798    1.000
bge-small-en-v1.5 · hybrid         0.801  0.646  1.000  1.000  0.845    1.000
bge-small-en-v1.5 · hybrid+rerank  0.790  0.646  0.958  1.000  0.836    1.000
```

**The reranker did not help here — it marginally hurt** (hybrid+rerank MRR 0.790 < hybrid
0.801; R@5 0.958 < 1.000). Same lesson as move #1, plus a model-fit issue:

1. **Saturation, again.** Hybrid already gets R@5 = 1.0 / Hit@10 = 1.0 and the headroom is
   only at rank 1 (R@1 = 0.646). A reranker reorders *within* the candidate pool, so on
   file-level metrics where the right files are already in the pool, it can only shuffle —
   and any mistake shows up as a small regression.
2. **Model fit.** `ms-marco-MiniLM` is trained on web-passage relevance, not code. The
   research explicitly flagged that small-cross-encoder *code* reranking lift is inferred,
   not measured — this run is consistent with that caveat. A code-aware reranker
   (`CODERAG_RERANK_MODEL=jinaai/jina-reranker-v2-base-multilingual` or
   `BAAI/bge-reranker-base`) is worth trying, but those are larger.

**Conclusion across moves #1 and #2:** the recurring blocker is that *this repo's benchmark
is too small and saturated to discriminate any retrieval improvement*. The feature is built,
tested, and opt-in, but **proving its value requires a larger, harder, non-saturated
benchmark** (a 1k+-file external repo and/or symbol-level + cross-file conceptual queries).
That is the true critical path for the "win the eval" objective — accuracy techniques can't
be validated until the benchmark has headroom.

## Dataset format

JSONL, one case per line:

```json
{"query": "fix retry backoff on 429", "relevant_files": ["coderag/llm.py"], "relevant_symbols": ["stream_answer"], "id": "abc123", "source": "git"}
```

`relevant_symbols` and `id`/`source` are optional. Mine with `--build`, or hand-author cases
for queries you care about (the natural-language "where is X handled" questions where semantic
retrieval should beat grep).

## Library API

```python
from coderag import CodeRAG, Config
from coderag.eval import build_from_git, compare_modes, evaluate

cr = CodeRAG(Config.from_env())
cr.index()
cases = build_from_git(cr.config.watched_dir, max_cases=200)

for r in compare_modes(cr, cases):          # dense / bm25 / hybrid
    print(r.label, r.as_dict())

# Or score any retriever callable directly:
res = evaluate(cr.search, cases, level="file")
print(res.recall, res.mrr)
```
