# Semantic Caching for Reducing Cost and Latency in Cloud-Hosted LLM (Microsoft Azure)

**Course:** CS489 — Cloud Computing  
**Cloud Platform:** Microsoft Azure  
**Team Members:**
- Shahd Ahmed Dardir (`246719`)
- Islam Adel Abdelmonem (`243033`)
- Omar Osama Khalil (`241295`)

---

## 1. Project Overview

This project designs, deploys, and benchmarks a production-grade **Semantic Caching Service on Microsoft Azure** that reduces response tail latency, redundant token consumption, and API costs for cloud-hosted Large Language Model (LLM) requests without sacrificing response correctness or tenant data isolation.

Instead of forwarding every natural-language prompt directly to Azure OpenAI:
1. **Safety & Isolation Guardrails** check for time-sensitive queries, PII/credentials, and compute a cryptographic composite partition key `(tenant_id, scope, model_deployment, embedding_deployment, prompt_version, system_prompt_hash)`.
2. **Dense Vector Embedding** encodes cache-eligible prompts using Azure OpenAI `text-embedding-3-small`.
3. **Distributed Vector Search** queries a shared **Azure Managed Redis (`Balanced B0`)** RediSearch HNSW cosine index pre-filtered by `scope_key` and non-expired TTL.
4. **Calibrated Threshold Gate ($\tau^*$)** compares cosine similarity against a threshold calibrated on a disjoint validation split (`data/processed/validation_queries.json`) to bound false-positive hits on *hard-negative near-misses*.
5. **Hit / Miss Handling** returns cached answers in milliseconds on hits, or invokes Azure OpenAI `gpt-4.1-mini` on misses and stores the normalized vector, answer, TTL, and token-savings metadata.
6. **Direct Cloud Telemetry** logs redacted request metrics to **Azure Monitor / Log Analytics / Application Insights** and syncs datasets, raw JSONL logs, CSV/Markdown tables, and PNG charts directly to **Azure Blob Storage** (`raw/`, `processed/`, `results/`) via passwordless **Azure Managed Identity**.

---

## 2. Repository Structure

```text
semantic-caching-project/
├── backend/
│   ├── app/
│   │   ├── main.py                 # FastAPI app factory, lifespan, Azure Monitor OpenTelemetry
│   │   ├── config.py               # Validated environment config (Managed Identity by default)
│   │   ├── api/routes.py           # /health, /api/v1/query, /api/v1/metrics, /api/v1/cache/*
│   │   ├── cache/
│   │   │   ├── base.py             # Composite scope isolation key, L2 norm, cosine similarity
│   │   │   ├── in_memory.py        # LFU+TTL in-memory semantic vector cache (tests/fallback)
│   │   │   └── redis_cache.py      # Azure Managed Redis RediSearch HNSW + Entra ID auth
│   │   ├── models/schemas.py       # Pydantic v2 request/response/telemetry schemas
│   │   └── services/
│   │       ├── guardrails.py       # Time-sensitive & PII bypass + sensitive log redaction
│   │       ├── cost_calculator.py  # Verified Dec 2026 Azure OpenAI USD token cost model
│   │       ├── llm_service.py      # AsyncAzureOpenAI with DefaultAzureCredential (no keys!)
│   │       ├── storage_service.py  # Direct Azure Blob Storage SDK client (raw/processed/results)
│   │       ├── metrics_store.py    # Mean/P50/P95 aggregator & redacted JSONL audit writer
│   │       └── orchestrator.py     # Approach A (Baseline) & Approach B (Semantic Cache) engine
│   └── tests/                      # Automated unit, Redis protocol, ASGI API & evaluation tests
├── data/
│   ├── raw/qqp_sample_pairs.json   # Sampled Quora Question Pairs (GLUE QQP) with labels, seed & source SHA-256
│   └── processed/
│       ├── validation_queries.json # 200 QQP pairs -> 400-query calibration stream (tau* tuning ONLY)
│       └── test_queries.json       # 120 disjoint QQP pairs -> 240-query held-out benchmark stream
├── experiments/
│   ├── build_datasets.py           # Builds data/raw & data/processed (default: Quora QQP; --source synthetic)
│   ├── qqp_dataset.py              # Downloads GLUE QQP, samples balanced disjoint splits, builds arrival streams
│   ├── calibrate_threshold.py      # Sweeps tau in [0.40, 0.99] on the validation split
│   ├── analyze_results.py          # CIs, break-even, per-category, hard-negative margins, sweep chart, demo picks
│   ├── baseline.py                 # Approach A runner (direct LLM)
│   ├── semantic_cache.py           # Approach B runner (proposed semantic cache)
│   ├── benchmark.py                # Matched A-vs-B runner + direct Azure Blob sync
│   ├── evaluation.py               # Computes all 10 metrics, CSV/MD tables & 4 PNG charts
│   └── results/                    # Output directory populated ONLY by real experiment runs
├── infrastructure/
│   ├── main.bicep                  # Declarative Azure Bicep IaC (VNet, NSGs, NAT, MI, RBAC, Blob, Redis, AOAI, LB, Zonal VMSS, Monitor)
│   ├── cloud-init.yaml             # Ubuntu 24.04 LTS VMSS systemd startup bootstrap
│   └── parameters/prod.bicepparam  # Parameter template (no secrets)
├── scripts/
│   ├── deploy_azure.sh             # One-command Azure Bicep + Blob dataset deployment
│   ├── load_test.py                # Concurrent Multi-AZ & VMSS Autoscale load generator
│   └── cleanup_azure.sh            # Idle VMSS deallocation (`stop`) & full teardown (`destroy`)
├── docs/
│   ├── architecture.md             # Deployment-accurate Azure architecture & security boundaries
│   ├── deployment.md               # Azure setup, 3-member RBAC, and Portal screenshot checklist
│   ├── demo_script.md              # Timed 10-minute 3-speaker live Azure demo script
│   └── team_guide.md               # How Shahd and Omar sign in, verify and test
├── Dockerfile                      # Hardened non-root Python 3.12 container image
├── requirements.txt                # Pinned Python dependencies
└── .env.example                    # Safe configuration example without credentials
```

---

## 3. Local Setup & Verification Commands

```bash
# 1. Create virtual environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. Run the automated unit & API integration test suite
pytest -v

# 3. Build the datasets from Quora Question Pairs (GLUE QQP; downloads a 3.7 MB parquet, seed 489)
python3 -m experiments.build_datasets

# 4. Run the FastAPI service locally (configure .env from .env.example first)
cp .env.example .env
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

---

## 4. Results (measured on Azure, 18 Dec 2026)

Dataset: **Quora Question Pairs** from the GLUE benchmark (Wang et al., ICLR 2019), labelled validation split.
Calibration on 200 pairs (400 queries); test on 120 disjoint pairs (240 queries; 1 pair removed because Azure
OpenAI's content filter refused a question, see `experiments/results/excluded_queries.json`).
Calibrated threshold **τ\* = 0.92** (≤ 5 % wrong cache hits on the calibration split).

| | No cache | Fixed τ = 0.86 (hand-picked) | **Calibrated τ\* = 0.92 (ours)** |
|---|---|---|---|
| Answers served from cache | – | 26 / 238 (10.9 %) | 12 / 238 (5.0 %) |
| Wrong cache answers on the 60 labelled near-miss questions | – | 4 | **1** |
| Token cost change [95 % CI] | – | −12.0 % [−17.3, −7.2] | −5.6 % [−9.6, −1.9] |
| Mean latency change [95 % CI] | 2.7 s per request | −4.5 % [−16.5, +9.1] | +2.3 % [−11.4, +17.8] |

Full analysis: [`experiments/results/analysis.md`](experiments/results/analysis.md) · charts:
`calibration_sweep.png`, `breakeven_hit_rate.png`, `latency_comparison.png`, `cost_savings_comparison.png`,
`api_calls_and_hit_rate.png`, `quality_and_error_analysis.png` (in `experiments/results/`; fixed-threshold run in
`experiments/results/static_tau086/`). The first runs on a hand-written question set are kept in
`experiments/results/archive_synthetic_dataset/`.

---

## 5. Azure Configuration (what is deployed)

Everything below is created by one Bicep template, [`infrastructure/main.bicep`](infrastructure/main.bicep),
through [`scripts/deploy_azure.sh`](scripts/deploy_azure.sh). Diagram: [`docs/architecture.drawio`](docs/architecture.drawio).

| Setting | Value |
|---|---|
| Subscription / region | Azure for Students · **Sweden Central** (`swedencentral`) · resource group `rg-cs489-semcache` |
| Network | VNet `10.48.0.0/16`: `snet-public-admin` 10.48.1.0/24 (SSH only from the team's /32), `snet-private-app` 10.48.2.0/24 (VMs, no public IPs, NSG allows port 8000 from the load balancer only), `snet-private-data` 10.48.3.0/24 (reserved). Outbound via NAT Gateway; service endpoints for Storage and Cognitive Services |
| Compute | VM Scale Set, `Standard_E2as_v5` (2 vCPU, 16 GiB), Ubuntu 24.04 LTS, SSH key only, `infrastructure/cloud-init.yaml`, 32 GiB Standard SSD, zones 1 and 2, autoscale 1–2 instances (out above 60 % CPU, in below 25 %) |
| Load balancer | Standard, public IP `4.225.74.109`, TCP 80 → 8000, health probe `GET /health` |
| LLM | Azure OpenAI S0: `gpt-4.1-mini` (2025-04-14) and `text-embedding-3-small`, GlobalStandard, 20K TPM each |
| Cache | Azure Managed Redis `Balanced_B0`, RediSearch HNSW cosine index, TLS port 10000, Entra ID auth (access keys disabled) |
| Storage | Storage account (Standard_LRS, Hot): containers `raw`, `processed`, `results`; versioning on; public blob access off; TLS 1.2 |
| Identity & access | User-assigned managed identity on every VM with Storage Blob Data Contributor, Cognitive Services OpenAI User, Monitoring Metrics Publisher and a Redis access policy. No keys or passwords in code or config. Team members are Entra ID users with least-privilege roles (`scripts/grant_team_access.sh`) |
| Monitoring | Log Analytics workspace, Application Insights (app logs), alerts `alert-high-cpu` and `alert-lb-health` emailing an action group |

Why these choices (and what failed first: B-series VM sizes unavailable, gpt-5-mini without quota): see
[`docs/architecture.md`](docs/architecture.md) and [`HANDOFF.md`](HANDOFF.md) section 2.

---

## 6. Reproducing the Results

### 6.1 Without Azure (about 2 minutes) — regenerate every table and chart from the committed raw records

Each benchmark request is saved as one JSON line (`baseline_results.jsonl`, `semantic_cache_results.jsonl`).
These commands rebuild all tables and charts from them; the numbers are identical to the committed ones.

```bash
pip install -r requirements.txt
# comparison tables + 4 charts, calibrated run and fixed-threshold run
python3 -m experiments.evaluation --output-dir /tmp/rerun/calibrated
python3 -m experiments.evaluation --baseline experiments/results/static_tau086/baseline_results.jsonl \
  --proposed experiments/results/static_tau086/semantic_cache_results.jsonl --output-dir /tmp/rerun/static
# three-way analysis with confidence intervals, break-even and threshold-sweep charts
python3 -m experiments.analyze_results --run calibrated=experiments/results \
  --run static_0.86=experiments/results/static_tau086 --out /tmp/rerun/analysis.md
```

### 6.2 Rebuild the dataset (deterministic)

```bash
python3 -m experiments.build_datasets          # downloads GLUE QQP (3.7 MB), seed 489
```
Produces the same `data/processed/*.json`; `data/raw/qqp_sample_pairs.json` records the source file's SHA-256 so
you can confirm it is the same data.

### 6.3 Full rerun on Azure (about 1.5 hours, under $1 of tokens)

Run from Azure Cloud Shell (Bash) at the repository root. The deploying account needs Owner (or Contributor +
User Access Administrator) on the subscription; to only rerun experiments on an existing deployment, the roles
given by `scripts/grant_team_access.sh` are enough.

```bash
# 1. Deploy the whole stack (defaults: swedencentral, gpt-4.1-mini, Standard_E2as_v5)
./scripts/deploy_azure.sh                      # prints the Load Balancer URL at the end
export LB_URL="http://<LOAD_BALANCER_IP>"
export AZURE_OPENAI_ENDPOINT="https://<your-aoai-name>.openai.azure.com/"
export AZURE_OPENAI_CHAT_DEPLOYMENT="gpt-4.1-mini"
export AZURE_STORAGE_ACCOUNT_URL="https://<your-storage-name>.blob.core.windows.net/"

# 2. Dataset -> Blob raw/ and processed/
python3 -m experiments.build_datasets --upload-to-blob

# 3. Calibrate tau* on the validation split (prints the sweep; writes calibration_report.json)
python3 -m experiments.calibrate_threshold --from-blob

# 4. No cache vs calibrated cache on the test split (uploads to Blob results/)
python3 -m experiments.benchmark --api-url "$LB_URL" --from-blob --upload-to-blob

# 5. No cache vs fixed tau = 0.86
python3 -m experiments.benchmark --api-url "$LB_URL" --threshold 0.86 \
  --output-dir experiments/results/static_tau086 --from-blob

# 6. Analysis, charts and live-demo examples
python3 -m experiments.analyze_results --run calibrated=experiments/results \
  --run static_0.86=experiments/results/static_tau086

# 7. Autoscale under load (B6) - see the script header; restore production thresholds afterwards
./scripts/autoscale_demo.sh traffic && ./scripts/autoscale_demo.sh restore

# 8. Stop the VMs when idle; delete everything after grading
./scripts/cleanup_azure.sh stop
./scripts/cleanup_azure.sh destroy
```

| Result | Produced by | Output |
|---|---|---|
| Dataset (raw sample + query streams) | step 2 | `data/raw/qqp_sample_pairs.json`, `data/processed/*.json`, Blob `raw/`, `processed/` |
| Threshold τ\* and sweep | step 3 | `experiments/results/calibration_report.json`, `calibration_sweep.png` (step 6) |
| Calibrated vs no cache | step 4 | `experiments/results/*.jsonl`, `comparison_report.md`, 4 PNG charts, Blob `results/latest/` |
| Fixed 0.86 vs no cache | step 5 | `experiments/results/static_tau086/` |
| Three-way analysis, break-even, demo examples | step 6 | `analysis.md`, `breakeven_hit_rate.png`, `demo_candidates.json` |
| Autoscale evidence | step 7 | console output + Portal *VMSS → Scaling → Run history* |

**What will match exactly and what will vary.** The dataset (same seed and source file), τ\* and which questions
are served from the cache depend only on the data and the embedding model, so they repeat. Latency and token
counts depend on Azure OpenAI's response time and answer length, so a rerun gives slightly different milliseconds
and cents; the confidence intervals in `analysis.md` show how large that run-to-run noise is. A question refused
by Azure's content filter is excluded from both approaches and listed in `excluded_queries.json`.

---

## 7. Implementation Status

| Component | Status | Evidence |
|---|---|---|
| FastAPI service: baseline and semantic-cache modes, guardrails, tenant isolation | Done, 11/11 tests pass | `backend/`, `backend/tests/` (`pytest -v`) |
| Azure stack (VMSS in 2 zones, load balancer, VNet/NSGs/NAT, Managed Redis, Azure OpenAI, Blob, Monitor, managed identity) | **Deployed and running** in Sweden Central | `infrastructure/main.bicep`, Portal screenshots in the report |
| Dataset (GLUE QQP) in Blob Storage | Done | `data/`, Blob `raw/` and `processed/` |
| Calibration + three-way benchmark on Azure | Done (18 Dec 2026) | `experiments/results/` |
| Autoscale under load across 2 zones | Done: scale-out 1 → 2, scale-in, 50/50 traffic split, 0 errors | `scripts/autoscale_demo.sh`, Portal run history |
| Team access (one Entra user per member, least privilege) | Done | `scripts/grant_team_access.sh` |
| Bonus C3 (infrastructure as code) | Done (Bicep) | `infrastructure/main.bicep`, Portal *Deployments* |
| Bonus C1 (containers) / C2 (serverless) | Not done | `Dockerfile` only |
