# Winning the Code-Retrieval Eval: A Strategy for CodeRAG

> Research synthesis — how to make CodeRAG more **accurate**, **efficient**, and **faster** at
> code retrieval than (a) agentic grep loops (Claude Code, Codex) and (b) commercial semantic
> code search (Cursor, Sourcegraph/Cody, Augment), under a hard constraint: **everything must run
> locally with no API key / no paid LLM calls.**
>
> Confidence levels: **[H]** well-sourced primary, **[M]** secondary/needs re-verification,
> **[?]** contested / sources disagree.

---

## TL;DR — the plan, in priority order

| # | Move | Expected lift | Cost | Stays local? |
|---|------|---------------|------|--------------|
| 0 | **Build the eval harness first** (SweRank/Agentless protocol on real repos) | — (makes claims provable) | Low | ✅ |
| 1 | **Swap default embedder** `bge-small` → **CodeRankEmbed (137M)** | ~+14 CoIR NDCG@10 (45.8 → 60.1) | One model swap, still ONNX/CPU | ✅ |
| 2 | **Add a two-stage cross-encoder reranker** (retrieve top-100 → rerank top-8) | +5 to +15 nDCG/MRR | ~30 ms/query CPU (ONNX) | ✅ |
| 3 | **Tune & route hybrid fusion** (BM25 for identifiers/code↔code, dense for NL; sweep RRF) | a few nDCG points; big latency win | Low | ✅ |
| 4 | **Structure-aware retrieval** (tree-sitter call/import graph + PageRank expansion) | ~+2 pts localization | Medium build | ✅ |
| 5 | **Query expansion / HyDE** — *gated to NL queries only* | mixed; can **hurt** private identifiers | +25–60% latency | ✅ (small local LLM) |

The first two moves alone plausibly take CodeRAG from a bottom-quartile CoIR retriever to one
competitive with 7B proprietary models — without leaving the local/zero-key envelope.

---

## 0. Build the eval harness first (priority 0)

You cannot claim "more accurate" without a number, and the number protects the claim. Copy the
**SweRank / Agentless localization protocol** [H]:

- **Queries:** merged PRs / closed issues → use issue title+body (or commit message) as the query.
- **Ground truth:** the files (and, for function-level, the functions) changed by the fixing
  PR/commit diff. This is exactly how SweRank built its 67,341-pair "SweLoc" corpus from 3,387
  repos. [M] (arXiv 2505.07849)
- **Filtering:** drop docs-only/trivial PRs; apply a consistency filter (SweRank used K=20).
- **Metrics:** report **file & function recall@{1,5,10} + MRR** (mirror Agentless/SweRank so your
  numbers are directly comparable to published baselines). Use **nDCG@10** for multi-file PRs. [H]
- **Baselines to beat:** BM25 (the SWE-bench baseline), a stock dense embedder (bge/gte/OpenAI),
  and an Agentless-style LLM localizer. [H]
- **External sanity checks:** run the retriever on **CoIR (NDCG@10)** and **CodeSearchNet (MRR)**;
  both ship as pip-installable, BEIR/MTEB-schema frameworks. [H] (arXiv 2407.02883, 1909.09436)

**Bars worth targeting:** SweRank reports ~96% file Acc@5 and ~88.7% function Acc@10 on
SWE-bench-Lite; LocAgent ~92.7% file accuracy. [M] These are end-to-end localization systems
(retriever + reranker + sometimes an LLM), so they're aspirational ceilings, not retriever-only.

**Why retrieval matters at all (the framing stat):** on SWE-bench, swapping BM25 context for the
gold "oracle" files more than doubled Claude 2's resolve rate (1.96% → 4.8%); BM25 missed *all*
needed files in nearly half of instances. [H] (arXiv 2310.06770) Better retrieval is the lever.

---

> **Update (measured).** The eval harness (§0) is now built, and move #1 was tested on this
> repo: `bge-small` vs `jina-embeddings-v2-base-code` (fastembed does **not** ship
> CodeRankEmbed — it needs a custom ONNX export, tracked as follow-up). On a 24-case curated
> NL→file set the code-specific model did **not** clearly win — the small repo saturates
> (bge already at Hit@10 = 1.0), so the published CoIR gap didn't transfer. The validated
> win was **hybrid > dense > BM25 for both models**. See [docs/eval.md](../eval.md). Net: keep
> bge-small as default; a model swap needs a larger/harder benchmark to justify, and the
> rank-1 headroom points at the reranker (§2) as the better next bet.

## 1. Upgrade the embedding model (highest single accuracy jump)

**Current state:** CodeRAG defaults to `BAAI/bge-small-en-v1.5`, which scores only **~45.8 CoIR
NDCG@10** — generic text embedders are markedly weaker than code-specialized ones on code. [H]
(Granite R2 paper, arXiv 2508.21085)

**Recommended default → `CodeRankEmbed` (137M):** 8192-token context, **60.1 CoIR NDCG@10 / 77.9
CodeSearchNet MRR** — exceptional accuracy-per-byte that rivals 7B proprietary models, and small
enough for ONNX/CPU. [H] (cornstack/CodeRankEmbed; arXiv 2412.01007) That's roughly **+14 CoIR
points over the current default from a single swap.**
⚠️ Verify its exact license (it's an Arctic-Embed-M-Long fine-tune) before shipping as default.

**Permissively-licensed alternatives (Apache-2.0):**
- **CodeSage-base-v2 (356M)** — ~64.56 CoIR [M, re-verify], Matryoshka dims (flexible truncation).
- **gte-modernbert-base (149M)** — strong dual text+code model, 8192 ctx, good general fallback.
- **nomic-embed-code (7B, Apache-2.0)** — SOTA-ish on CodeSearchNet, but **needs a GPU**; offer as
  an opt-in "accuracy" backend, not the local default. [H]

**License landmines to avoid as defaults:** SFR-Embedding-Code (all sizes) and jina-code-embeddings
are **CC-BY-NC-4.0 (non-commercial)**; Qodo-Embed-1-7B is commercial-license (its 1.5B is open
under OpenRAIL++-M, 68.53 CoIR). [H] Voyage-code-3 is API-only — reference point only. [H]

> ⚠️ **Metric-scale trap.** Two "code retrieval" scales circulate and get conflated: **CoIR-paper
> NDCG@10** (values in the 40s–70s) vs the **MTEB-Code leaderboard average** (values ~78–90). The
> same model shows up as "71.5" and "79.31". Always compare within one scale. [H]

---

> **Update (built & VALIDATED).** The optional two-stage reranker is implemented
> (`config.rerank`, `coderag/retrieval/rerank.py`, fastembed `TextCrossEncoder`, zero new
> deps) and tested. It showed **no lift at the saturated file level**, but once the benchmark
> was made non-saturated via **symbol-level** ground truth (`build_from_git(symbols=True)`),
> the same off-the-shelf `ms-marco-MiniLM` reranker delivered the predicted lift: **R@1
> 0.183 → 0.283 (+55%), MRR 0.420 → 0.514, nDCG@10 0.369 → 0.448**. The earlier null result
> was a benchmark artifact, not a property of the technique. Evaluate at symbol level. See
> [docs/eval.md](../eval.md).

## 2. Add a local cross-encoder reranker (highest-ROI bolt-on)

The evidence converges: **a small ONNX cross-encoder reranking the top-100 down to top-8 is the
single best accuracy add-on for a local-first engine.**

- **Expected lift:** +5 to +15 nDCG/MRR points, largest when first-stage recall is weak. [H]
  (arXiv 2212.06121; multiple RAG benchmarks). One benchmark saw Hit@1 jump 62.7% → 83.0%. [M]
- **Latency (the local constraint):** FlashRank's `ms-marco-MiniLM-L-12-v2` (~4 MB, ONNX, CPU-only)
  adds **~31 ms/query** mean over 100 candidates; sub-20 ms for 50. [H] (FlashRank;
  clouatre-labs/rag-reranking-benchmarks) Unoptimized PyTorch is 100–300 ms — **so ship ONNX/int8**.
- **Canonical design:** retrieve top-100 → rerank → top-8. [H] (CoRNStack used window=10/step=5 for
  listwise; pointwise cross-encoders are simpler and cheaper.)
- **Drop-in models:** FlashRank `ms-marco-MiniLM-L-12-v2`, or `bge-reranker-base` / `bge-reranker-v2-m3`
  in ONNX-int8 (community ONNX builds exist). [H]
- **Code-aware option:** Qwen3-Reranker-0.6B is the best *small code-aware* reranker (MTEB-Code 73.4),
  but ~0.5–1 s/query on CPU — borderline interactive; quantize and benchmark before adopting. [M]
- **Total local budget:** FAISS ANN (single-digit ms) + ONNX rerank (~30–60 ms) → **well under 100 ms**,
  still far faster than an agent's multi-round grep/read loop.

**Caveat / gap:** there's no published head-to-head of *small* cross-encoders on a *code* benchmark
(CoIR). The strongest code-reranking result (CoRNStack, +2.8 to +12.2 MRR) uses a 7B reranker. The
small-model code lift is **inferred, not directly measured** — your harness should confirm it. [?]

**Alternative architecture — ColBERT / late interaction:** `answerai-colbert-small-v1` (33M) beats
bge-base on BEIR and searches on CPU in milliseconds; it's a strong *first-stage* upgrade or
same-size reranker. [H] But it's a multi-vector index change (higher per-token storage), not a cheap
bolt-on. Treat as a later experiment, not a v1 move.

---

## 3. Tune and route the hybrid fusion you already have

> **Update (implemented & validated).** Query-type-aware fusion weighting now exists
> (`config.adaptive_fusion`, `coderag/retrieval/query_type.py`, `coderag eval --adaptive`). On
> symbol-level eval it is a **Pareto improvement** over fixed 1:1 hybrid: NL queries +0.070 MRR
> / +20% R@1 (leaning dense), identifier queries unchanged. **The "BM25-up for identifiers"
> half of the hypothesis was refuted** — up-weighting BM25 there *hurt* (short identifiers are
> lexically ambiguous; the embedder already matches them), so the code-side default is neutral.
> Off by default pending larger-repo validation. See [docs/eval.md](../eval.md).
>
> **Generalization update — refuted on a larger repo.** On `pydantic` adaptive *hurt* (MRR
> 0.286 vs hybrid 0.361) because commit-message queries embed exact API names; the dense-vs-BM25
> ranking flips by repo, and fixed 1:1 hybrid is the robust default. Keep adaptive off. See
> [external-validation.md](external-validation.md).

CodeRAG already does dense + BM25 + RRF — the literature says that's the right foundation; the wins
are in **routing and tuning**:

- **Route by query type.** For **code→code (PL→PL)** retrieval, BM25 with word-level splitting
  *significantly beats* dense and is ~an order of magnitude faster; for **NL→code**, dense wins. [H]
  (arXiv 2510.20609) Detecting "is this query an identifier/snippet vs natural language" and
  weighting accordingly is a cheap, high-value heuristic.
- **BM25 is the efficiency anchor.** Retrieval latency varies up to 200× across configs; "BM25 +
  word splitting offers the best quality–latency trade-off." [H] Keep BM25 fast and dominant for
  exact identifiers — exactly where pure-embedding tools (and Cursor's own data) show weakness.
- **RRF tuning.** k≈60 is a fine default (Elastic says RRF needs no tuning), but a tuned hybrid beat
  vanilla RRF by ~4 nDCG points on one benchmark — so **sweep k and per-retriever weights once you
  have eval data.** [M] (WANDS is e-commerce, not code — re-verify on your harness.)
- **Complementarity is real:** sparse excels at entity/identifier lookup and domain terminology;
  dense excels at paraphrase/semantic generalization; **fusion + rerank beats either alone "by a
  large margin."** [H] This *is* the gap neither pure-grep agents nor single-modality embedding
  tools fully exploit.

---

> **Update (built & VALIDATED; direction matters).** Structure-aware 1-hop expansion now
> ships: `config.graph_expansion` (`coderag/retrieval/graph.py`, `coderag eval --graph`).
> After hybrid fusion, the top seed hits are expanded with their **callees** — the
> definitions of what each seed *calls*, parsed from the seed's text and resolved through
> the store's symbol index (no schema change, no new dependency, no PageRank). Neighbors are
> fused back in at a small `graph_weight` so they add recall without overpowering the direct
> signal.
>
> **The edge direction was the whole game.** The first cut expanded the *opposite* edge — a
> symbol's **callers** (chunks mentioning it, via FTS) — and it **measurably hurt**:
> symbol-level MRR on flask 0.373 → 0.310 (−17%), 31 cases worse vs 6 better. Callers of a
> relevant symbol are rarely relevant themselves, so they only inject noise. Flipping to
> **callees** turned it into a small, **generalizing** win across three external repos
> (200-case symbol-level sets mined from git history):
>
> | repo | hybrid MRR | +graph MRR | hybrid R@10 | +graph R@10 |
> |------|-----------|-----------|-------------|-------------|
> | flask    | 0.373 | **0.391** | 0.339 | **0.346** |
> | requests | 0.379 | 0.384 | 0.394 | **0.406** |
> | click    | 0.437 | **0.450** | 0.294 | **0.301** |
>
> At `graph_weight=0.15` it is a **strict Pareto improvement** (every metric up on every
> repo); higher weights trade a little rank precision for marginal recall and eventually
> regress. **Off by default** (the lift is real but small — the predicted ~2-pt range — and
> opt-in keeps the zero-config engine minimal). Full PageRank / k-hop ego-graph expansion
> remains future work.

## 4. Structure-aware retrieval (real but modest; phase 2)

Graphs help decide *what* to retrieve, and all of these build **locally via tree-sitter**:

- **RepoGraph** (tree-sitter dependency graph + k-hop ego-graph) lifted SWE-bench-Lite resolve rates
  ~2–2.7 pts across four frameworks (best: 1-hop + flatten). [H] (arXiv 2410.14684)
- **GraphCodeBERT** (data-flow-aware) raised CodeSearchNet MRR ~+2 pts over CodeBERT, consistent
  across 6 languages (p<0.01). [H] (arXiv 2009.08366)
- **Aider's repo map** = tree-sitter symbol graph + **PageRank** over the file dependency graph,
  token-budgeted (~1k tokens), 130+ languages — the canonical engineering pattern for
  structure-aware context selection. [H] (aider.chat/2023/10/22/repomap.html)
- **CodeGRAG** (control/data-flow graph view) gave small local models +5–6 pts on generation. [H]

**Verdict:** worth building as a retrieval-expansion/rerank signal (1-hop neighbors of top hits),
but gains are modest (~2 pts) and it's more engineering than moves #1–3. Do it after the eval +
embedder + reranker land.

---

## 5. Query expansion / HyDE — double-edged, gate carefully

- HyDE (generate a hypothetical code snippet, embed *that*) bridges the NL↔code gap and improves
  recall in general RAG. [M] But **no code-specific benchmark number surfaced** — unproven on code. [?]
- **It can actively hurt** exactly your hardest case: LLM query expansion degraded retrieval on
  *unfamiliar/ambiguous* queries (−10 NDCG@10 on unfamiliar; −17 Recall@100 on high-ambiguity). [H]
  (arXiv 2505.12694) Private-codebase identifiers/internal APIs are precisely "unfamiliar." 
- **Cost:** +25–60% latency (extra small-model generation + second embedding pass). [M]

**Verdict:** if used at all, **gate it to clearly natural-language queries** and never to
identifier-like queries. Low priority; measure on the harness before enabling by default.

---

## The agentic-grep baseline — what you're actually up against

This debate is **genuinely contested**; sources have skin in the game. Be honest about it.

**The anti-embedding camp (grep + read loops win):**
- **Claude Code:** Boris Cherny — *"Claude Code doesn't use RAG currently… agentic search
  out-performed RAG for the kinds of things people use Code for."* Early versions used a local
  vector DB and dropped it. Stack = Glob + Grep (ripgrep) + Read, on demand. [H] (HN 43164253)
- **Cline:** *"no RAG, no embeddings, no vector databases"* — by design. Their mechanism arguments:
  chunking "tears apart logic" (a call in chunk 47, its def in chunk 892); an index is "a snapshot
  frozen in time" that drifts stale; embeddings double your IP attack surface. [H]
- **Sourcegraph Cody:** *removed* embeddings entirely in v5.3 (scaling to 100k+ repos, security,
  maintenance) — "the most important aspect is getting the files, not the algorithm." [H]
- **Augment:** for SWE-bench, *"grep and find were sufficient… embedding-based retrieval was not the
  bottleneck"* — though they say embeddings are still "critical … in real use." [H]
- The security argument has teeth: **Vec2Text reconstructs ~92% of 32-token inputs exactly** —
  embeddings are invertible and unrevocable, so they need original-text-level safeguards. [H]
  (degrades sharply >50–100 tokens, so the risk is bounded). CodeRAG's local-first stance is a
  direct answer to this.

**The pro-semantic counter-evidence (the opening you exploit):**
- **Cursor (publishes data):** semantic search + grep gives **+12.5% accuracy** (6.5–23.5% by model)
  over grep alone, **largest on 1,000+ file repos.** [H] They agree grep is the floor; embeddings
  raise the ceiling.
- **NVIDIA CORTEXA (the cleanest controlled result):** a fine-tuned code embedder (NV-EmbedCode)
  hits **71.95% recall, +31.28% over BM25** and +6.4% over Agentless on SWE-bench localization. [H]
  This strongly implies the "grep wins" results reflect *off-the-shelf embedders + naive chunking*,
  not embeddings in principle.
- Agentic loops are expensive: ~2.7× input tokens / 1.7× output tokens vs enhanced RAG, and up to
  83× higher latency sensitivity (poor KV-cache reuse). [M] (general agentic-RAG, not code-specific)

**Synthesis — the defensible thesis:** the grep camp's wins are real but measured on
**SWE-bench-style edit tasks with persistent agents and off-the-shelf embedders.** CodeRAG's
opening is the union of (a) where pure grep is documented to fail — conceptual / "where is X
handled" NL queries, large/unfamiliar repos (Cursor's 1,000+ file effect; CORTEXA's recall gap) —
**plus** (b) grep's strength on exact identifiers, captured by BM25, **plus** (c) a fine-tuned/
code-specific embedder and a reranker (CORTEXA shows that closes the gap). The literature's clearest
verdict — **fusion + rerank beats either modality alone** — is exactly the niche neither pure-grep
agents nor single-modality embedding products fully occupy. And being **local/zero-key** answers the
staleness (live watcher) and security (no code leaves the box; no invertible embeddings shipped out)
objections in one stroke.

---

## Open contradictions to resolve on your own harness

1. **Chunking [?]:** cAST claims AST chunking beats fixed-size on recall/SWE-bench (+1.8–4.3 Recall@5);
   a controlled study finds **sliding windows beat function-level chunking** on completion EM (function
   chunking was *worst*), and line-based ≈ syntax-aware across budgets. CodeRAG's symbol-aware chunking
   is well-suited to NL→code localization (your use case), but **don't assume AST splitting is strictly
   best** — test windowed/overlapping and hierarchical (parent-document) variants. Optimal chunk size
   was ~2,000 non-whitespace chars; bigger degraded. [H/?]
2. **Small reranker on code [?]:** lift is inferred from English benchmarks; confirm on CoIR/your harness.
3. **CoIR absolute numbers [M]:** several (Voyage/E5/ada; SweRank Acc@k; >0.78 CSN MRR) came via PDF
   parsing — re-verify against source tables before publishing.

## Sequencing recommendation

1. **Eval harness** (§0) — nothing is provable without it.
2. **CodeRankEmbed default** (§1) — biggest single jump, one swap, stays ONNX/CPU.
3. **ONNX cross-encoder reranker** (§2) — highest-ROI bolt-on, ~30 ms.
4. **Hybrid routing + RRF sweep** (§3) — cheap, big latency win, plays to BM25's identifier strength.
5. **MCP surface** — so agents (Claude Code/Codex) actually adopt CodeRAG as their retrieval tool.
6. **Graph expansion** (§4), then **gated HyDE** (§5) — measured, incremental.

---

### Key sources
CoIR (arXiv 2407.02883) · Granite R2 broad comparison (2508.21085) · CodeRankEmbed/CoRNStack
(2412.01007) · SweRank (2505.07849) · LocAgent (2503.09089) · SWE-bench (2310.06770) · CodeSearchNet
(1909.09436) · RepoGraph (2410.14684) · GraphCodeBERT (2009.08366) · chunking study (2605.04763) ·
budget/routing (2510.20609) · query-expansion risk (2505.12694) · Cursor semsearch (cursor.com/blog/semsearch)
· Cline (cline.bot/blog) · Sourcegraph Cody FAQ · Augment (jxnl.co / augmentcode.com) · NVIDIA CORTEXA
(research.nvidia.com/labs/adlr/cortexa) · FlashRank · mxbai-rerank-v2 · answerai-colbert-small-v1.
