# Baseline vs. Proposed Semantic Caching — Experimental Evaluation Report

- **Evaluated Workload Size:** `238` held-out test queries (`238` cache-eligible, `0` non-cacheable guardrail tests)
- **Distinction of Measured vs. Calculated Values:** Latencies, cache hits, false positives, and token counts are **directly measured** from API responses. Dollar amounts are **calculated** from measured token counts multiplied by verified Microsoft Azure OpenAI retail pricing.

## 1. Ten-Metric Head-to-Head Comparison Table

| # | Evaluation Metric | Type | Approach A (Baseline) | Approach B (Semantic Cache) | Delta / Improvement |
|---|---|---|---|---|---|
| 1 | Average Response Latency (ms) | Measured | 2724.12 ms | 2601.58 ms (Hits: 197.45 ms) | -4.50% |
| 2 | Median (P50) Response Latency (ms) | Measured | 1837.32 ms | 1942.94 ms | +105.62 ms |
| 3 | P95 Tail Response Latency (ms) | Measured | 7088.77 ms | 7302.88 ms | +214.11 ms |
| 4 | Semantic Cache Hit Rate (%) | Measured | 0.00% | 10.92% (26/238 all; 10.92% eligible) | +10.92 pp |
| 5 | Avoided LLM Requests (# and %) | Measured | 0 / 238 (0.00%) | 26 / 238 (10.92%) | -10.92% LLM calls |
| 6 | Token Consumption (Input / Output / Embed) | Measured | In: 10,774 | Out: 36,163 | Emb: 0 | In: 9,649 | Out: 31,745 | Emb: 3,186 | Saved 5,543 LLM tokens |
| 7 | Estimated Total API Cost (USD) | Calculated (Retail Rate) | $0.062170 | $0.054715 (incl. $0.000064 emb) | -$0.007455 |
| 8 | Estimated Net Cost Savings (USD & %) | Calculated (Net of Embed) | $0.000000 (0.00%) | $0.007455 (11.99%) | 11.99% net savings |
| 9 | Response Quality / Equivalence Accuracy | Measured | 100.00% (Token F1: 1.000) | 98.32% (Overall F1: 0.801; Hit F1: 0.650) | -1.68 pp |
| 10 | Incorrect Cache-Hit Rate (False Positives) | Measured | 0.00% | 15.38% (4/26 hits; 1.68% all) | 4 false hits |

## 2. Breakdown by Query Category

| Query Category | Total | Cache Hits | Correct Hits | Incorrect Hits (False Positives) | Guardrail Bypassed |
|---|---|---|---|---|---|
| `canonical_seed` | 119 | 0 | 0 | 0 | 0 |
| `hard_negative_near_miss` | 60 | 4 | 0 | 4 | 0 |
| `paraphrase` | 59 | 22 | 22 | 0 | 0 |

## 3. Honest Discussion of Trade-Offs and Limitations

1. **Cache-Miss Overhead Penalty:** On cache misses, Approach B incurs an extra embedding generation and vector search step (`miss_only_mean_latency_ms = 2896.42 ms`), so workloads consisting purely of unique one-off prompts pay a minor latency and embedding-token overhead (`$0.000064` total across all queries).
2. **Threshold Precision-Recall Trade-Off:** Raising the cosine similarity threshold $\tau^*$ eliminates false-positive matches on hard-negative near-misses (*same topic, different question*) at the cost of missing heavily reworded paraphrases. Lowering $\tau^*$ boosts hit rate but increases semantic drift risk.
3. **Cold-Start Warmup:** As noted in `vCache` (Schroeder et al., 2025), hit rate begins at `0%` on an empty cache and climbs only after canonical intents populate the vector index.
4. **Single-Turn Scope:** Following current production semantic caches, lookups operate on standalone queries scoped by `(tenant_id, scope, model, prompt_version)` rather than deep multi-turn conversational state.
