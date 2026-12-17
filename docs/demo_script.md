# Timed 10-Minute Live Presentation & Azure Demonstration Script (`D2`)

**Total Duration:** 10 minutes + Q&A  
**Speakers (All 3 Team Members Present & Active):**
- **Speaker 1 — Shahd Ahmed Dardir (`246719`):** Problem, Phase 1 Research Gap, Semantic Pipeline & Safety Guardrails *(0:00 – 3:15)*
- **Speaker 2 — Islam Adel Abdelmonem (`243033`):** Microsoft Azure Architecture, Security/RBAC/VNet/VMSS Design & Bicep IaC *(3:15 – 6:15)*
- **Speaker 3 — Omar Osama Khalil (`241295`):** Live Azure Cloud Demo (Miss -> Hit -> Near-Miss -> Guardrail -> Multi-AZ) & Experimental Results *(6:15 – 10:00)*

---

## Pre-Demo Checklist (15 Minutes Before Entering the Room)

1. Run `./scripts/cleanup_azure.sh start` and wait 2 minutes for VMSS instances in Zone 1 and Zone 2 to pass `/health`.
2. Export `export LB_URL="http://<YOUR_AZURE_LB_PUBLIC_IP>"` in a clean, large-font terminal.
3. Open 4 browser tabs signed into the Azure Portal:
   - **Tab 1:** Resource Group `rg-cs489-semcache` (showing VMSS, Load Balancer, VNet, NAT Gateway, Managed Redis, Azure OpenAI, Storage Account, Managed Identity, and `Deployments -> Succeeded`).
   - **Tab 2:** FastAPI interactive Swagger UI running live on Azure: `http://<YOUR_AZURE_LB_PUBLIC_IP>/docs`.
   - **Tab 3:** Storage Account -> Containers -> `results/latest/` showing uploaded JSONL logs, `comparison_table.csv`, and PNG charts.
   - **Tab 4:** Azure Monitor Dashboard & Log Analytics live log query.
4. Flush demo tenant cache once so the live demo starts deterministically clean:
   ```bash
   curl -s -X POST "$LB_URL/api/v1/cache/invalidate" \
     -H "Content-Type: application/json" \
     -d '{"tenant_id": "live_demo"}' | jq .
   ```

---

## Speaker-by-Speaker Script

### Part 1 — Shahd Ahmed Dardir (`0:00 – 3:15`)
- **0:00 – 1:10 (Problem & Economic Motivation):** Explain why cloud LLM calls take ~800–2,000 ms and why exact-string caches fail on natural language paraphrases. Show the verified Azure OpenAI Global token pricing: `text-embedding-3-small` (`$0.02/1M`) versus `gpt-4.1-mini` (`$0.40` input / `$1.60` output per 1M). One embedding costs well under 1% of one answer, so the cache saves money above a well-under-1% hit rate (exact value in `experiments/results/analysis.md`).
- **1:10 – 2:15 (Research Gap from Phase 1):** Summarize how our five 2025–2026 Phase 1 papers (`vCache`, `Liu et al.`, `Gill et al.`, `Krites`, `Biton & Friedman`) studied threshold errors, theoretical cost, hard negatives, and LFU eviction separately, whereas our system combines a **validation-calibrated cosine threshold ($\tau^* = 0.66$)**, **hard-negative precision evaluation on a held-out test split**, **TTL-bounded entries**, and **measured end-to-end cloud latency and USD cost** (the gap none of the five papers closes).
- **2:15 – 3:15 (Pipeline & Safety Guardrails):** Walk through the 8-step request flow in `orchestrator.py` and explain our 3 safety defenses: composite `(tenant_id, scope, model, prompt_version)` isolation, time-sensitive query bypass, and PII/token bypass + log redaction.

### Part 2 — Islam Adel Abdelmonem (`3:15 – 6:15`)
- **3:15 – 4:45 (Azure Architecture & Networking — Show Portal Tab 1):** Present the deployed architecture diagram matching `infrastructure/main.bicep`:
  - Custom VNet `10.48.0.0/16` with private app subnet `10.48.2.0/24` (zero public IPs on VMs), NSGs blocking `0.0.0.0/0` SSH, and outbound Azure NAT Gateway.
  - Zonal VMSS (`Ubuntu 24.04 LTS`, `Standard_E2as_v5`, 32 GiB Standard SSD) spread across **Availability Zones 1 & 2** behind a Standard Public Load Balancer (B-series sizes were unavailable in the region - a real capacity constraint worth mentioning).
  - Shared **Azure Managed Redis (`Balanced B0`)** RediSearch HNSW vector index so an answer cached by Zone 1 is immediately hit by Zone 2.
- **4:45 – 6:15 (Zero-Secret Security, Storage & Bicep IaC):** Show the User-Assigned Managed Identity RBAC assignments + 3 individual student Entra ID accounts (`B4`), Storage Account with public access disabled, versioning enabled, and `raw/processed/results` containers (`B3`), and the `Succeeded` Bicep deployment (`C3`).

### Part 3 — Omar Osama Khalil (`6:15 – 10:00`) — LIVE AZURE DEMO & RESULTS

Run these 4 live commands against `$LB_URL` in the terminal (or Swagger Tab 2):

1. **Command 1 — Cold Cache MISS (Calls Azure OpenAI `gpt-4.1-mini` & Populates Managed Redis):**
   ```bash
   curl -s -X POST "$LB_URL/api/v1/query" -H "Content-Type: application/json" -d '{
     "query": "How do Azure Managed Identities eliminate hardcoded credentials when accessing Blob Storage?",
     "mode": "semantic_cache",
     "tenant_id": "live_demo",
     "similarity_threshold": 0.66
   }' | jq '{source, cache_hit, latency_ms, cost_usd, served_by_instance, availability_zone}'
   ```
   *Point out:* `source: "llm"`, `cache_hit: false`, `llm_ms` ~900–1,800 ms, and note `availability_zone` (e.g., `"1"`).

2. **Command 2 — Paraphrased Query -> Fast Cross-Zone SEMANTIC HIT:**
   ```bash
   curl -s -X POST "$LB_URL/api/v1/query" -H "Content-Type: application/json" -d '{
     "query": "Explain how an Azure VM authenticates to Blob Storage using Managed Identity without storing API keys.",
     "mode": "semantic_cache",
     "tenant_id": "live_demo",
     "similarity_threshold": 0.66
   }' | jq '{source, cache_hit, similarity_score, matched_query, latency_ms, cost_usd, served_by_instance, availability_zone}'
   ```
   *Point out:* Different wording, yet `cache_hit: true`, `source: "semantic_cache"`, `similarity_score >= 0.66` (the calibrated $\tau^*$), `llm_ms: 0.0`, latency drops by >10×, `prompt_tokens: 0`, and it works across both AZ 1 and AZ 2 instances via shared Managed Redis!

3. **Command 3 — Hard-Negative Near-Miss ("Same Topic, Different Question") -> Safe MISS:**
   ```bash
   curl -s -X POST "$LB_URL/api/v1/query" -H "Content-Type: application/json" -d '{
     "query": "How do User Delegation SAS tokens grant temporary external access to a single Azure Blob?",
     "mode": "semantic_cache",
     "tenant_id": "live_demo",
     "similarity_threshold": 0.66
   }' | jq '{source, cache_hit, similarity_score, threshold_used}'
   ```
   *Point out:* Both mention Azure Blob authentication, so `similarity_score` is moderate but stays below the calibrated $\tau^* = 0.66$, preventing a false-positive answer. **Rehearse this before the defense:** the same query (test_026) missed in the benchmark; check its exact score and margin in the *Closest hard negatives* table of `experiments/results/analysis.md`, and swap in a hard negative with a wider margin if it is close.

4. **Command 4 — Safety Guardrail Bypass (Time-Sensitive / PII Query):**
   ```bash
   curl -s -X POST "$LB_URL/api/v1/query" -H "Content-Type: application/json" -d '{
     "query": "What is the exact current time in Cairo right now?",
     "mode": "semantic_cache",
     "tenant_id": "live_demo",
     "similarity_threshold": 0.66
   }' | jq '{source, cache_hit, cache_bypassed, bypass_reason}'
   ```
   *Point out:* `cache_bypassed: true`, `bypass_reason: "time_sensitive_query"`.

- **8:30 – 10:00 (Benchmark Results, Azure Monitor & Limitations):** Switch to **Tab 3 (`results/latest/`)** and your slides to show the 120-query held-out benchmark table and 4 charts (Mean/P50/P95 latency reduction, avoided LLM calls, net USD savings, and false-positive rate), flash **Tab 4 (Azure Monitor Dashboard & Alerts)**, and close honestly with trade-offs (miss embedding overhead, cold start, threshold sensitivity).
