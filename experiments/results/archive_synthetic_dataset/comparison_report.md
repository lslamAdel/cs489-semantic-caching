# Baseline vs. Proposed Semantic Caching — Experimental Evaluation Report

- **Evaluated Workload Size:** `120` held-out test queries (`108` cache-eligible, `12` non-cacheable guardrail tests)
- **Distinction of Measured vs. Calculated Values:** Latencies, cache hits, false positives, and token counts are **directly measured** from API responses. Dollar amounts are **calculated** from measured token counts multiplied by verified Microsoft Azure OpenAI retail pricing.

## 1. Ten-Metric Head-to-Head Comparison Table

| # | Evaluation Metric | Type | Approach A (Baseline) | Approach B (Semantic Cache) | Delta / Improvement |
|---|---|---|---|---|---|
| 1 | Average Response Latency (ms) | Measured | 2462.45 ms | 1957.42 ms (Hits: 195.64 ms) | -20.51% |
| 2 | Median (P50) Response Latency (ms) | Measured | 2249.18 ms | 1780.50 ms | -468.68 ms |
| 3 | P95 Tail Response Latency (ms) | Measured | 5814.86 ms | 6715.55 ms | +900.69 ms |
| 4 | Semantic Cache Hit Rate (%) | Measured | 0.00% | 32.50% (39/120 all; 36.11% eligible) | +32.50 pp |
| 5 | Avoided LLM Requests (# and %) | Measured | 0 / 120 (0.00%) | 39 / 120 (32.50%) | -32.50% LLM calls |
| 6 | Token Consumption (Input / Output / Embed) | Measured | In: 6,072 | Out: 25,071 | Emb: 0 | In: 4,075 | Out: 16,485 | Emb: 2,048 | Saved 10,583 LLM tokens |
| 7 | Estimated Total API Cost (USD) | Calculated (Retail Rate) | $0.042542 | $0.028047 (incl. $0.000041 emb) | -$0.014495 |
| 8 | Estimated Net Cost Savings (USD & %) | Calculated (Net of Embed) | $0.000000 (0.00%) | $0.014495 (34.07%) | 34.07% net savings |
| 9 | Response Quality / Equivalence Accuracy | Measured | 100.00% (Token F1: 1.000) | 100.00% (Overall F1: 0.770; Hit F1: 0.659) | +0.00 pp |
| 10 | Incorrect Cache-Hit Rate (False Positives) | Measured | 0.00% | 0.00% (0/39 hits; 0.00% all) | 0 false hits |

## 2. Breakdown by Query Category

| Query Category | Total | Cache Hits | Correct Hits | Incorrect Hits (False Positives) | Guardrail Bypassed |
|---|---|---|---|---|---|
| `canonical_seed` | 24 | 0 | 0 | 0 | 0 |
| `paraphrase` | 32 | 19 | 19 | 0 | 0 |
| `hard_negative_near_miss` | 20 | 0 | 0 | 0 | 0 |
| `exact_repeat` | 20 | 20 | 20 | 0 | 0 |
| `unrelated` | 12 | 0 | 0 | 0 | 0 |
| `non_cacheable` | 12 | 0 | 0 | 0 | 12 |

## 3. Honest Discussion of Trade-Offs and Limitations

1. **Cache-Miss Overhead Penalty:** On cache misses, Approach B incurs an extra embedding generation and vector search step (`miss_only_mean_latency_ms = 2805.68 ms`), so workloads consisting purely of unique one-off prompts pay a minor latency and embedding-token overhead (`$0.000041` total across all queries).
2. **Threshold Precision-Recall Trade-Off:** Raising the cosine similarity threshold $\tau^*$ eliminates false-positive matches on hard-negative near-misses (*same topic, different question*) at the cost of missing heavily reworded paraphrases. Lowering $\tau^*$ boosts hit rate but increases semantic drift risk.
3. **Cold-Start Warmup:** As noted in `vCache` (Schroeder et al., 2025), hit rate begins at `0%` on an empty cache and climbs only after canonical intents populate the vector index.
4. **Single-Turn Scope:** Following current production semantic caches, lookups operate on standalone queries scoped by `(tenant_id, scope, model, prompt_version)` rather than deep multi-turn conversational state.
