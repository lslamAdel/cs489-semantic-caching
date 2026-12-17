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

## 4. Azure Deployment & Reproducible Experiment Commands

See [`docs/deployment.md`](docs/deployment.md) for detailed prerequisites and Portal evidence checklists.

```bash
# 1. Deploy full Azure Bicep stack & upload datasets to Azure Blob Storage
export AZURE_LOCATION="swedencentral"
export REPO_GIT_URL="https://github.com/<your-org>/semantic-caching-project.git"
export ALERT_EMAIL="<your-email>"
./scripts/deploy_azure.sh

# 2. Calibrate similarity threshold tau* on validation split (avoids test-set tuning)
python3 -m experiments.calibrate_threshold --from-blob

# 3. Execute controlled Approach A (Baseline) vs Approach B (Semantic Cache) benchmark
#    against the live Azure Load Balancer endpoint and sync all artifacts to Blob `results/`
python3 -m experiments.benchmark \
  --api-url "http://<AZURE_LB_PUBLIC_IP>" \
  --from-blob \
  --upload-to-blob

# 4. Regenerate tables and 4 PNG comparison charts at any time from raw JSONL logs
python3 -m experiments.evaluation \
  --baseline experiments/results/baseline_results.jsonl \
  --proposed experiments/results/semantic_cache_results.jsonl \
  --calibration experiments/results/calibration_report.json

# 5. Demonstrate Multi-AZ Load Balancing & VMSS Autoscaling under concurrent load
python3 scripts/load_test.py --api-url "http://<AZURE_LB_PUBLIC_IP>" --concurrency 20 --requests 300

# 6. Stop/deallocate VMSS when idle, or destroy Resource Group after grading
./scripts/cleanup_azure.sh stop
./scripts/cleanup_azure.sh destroy
```

---

## 5. Transparent Implementation & Verification Status

Per strict academic integrity and engineering reproducibility standards, no Azure deployment claims or experimental results are fabricated:

| Component / Deliverable | Current Status | Verification Evidence |
|---|---|---|
| FastAPI backend (`main.py`, `/health`, `/api/v1/query`, `/api/v1/metrics`, `/api/v1/cache/invalidate`) | **Implemented & Tested locally** | Automated ASGI API test suite (`backend/tests/test_api_pipeline.py`) |
| Safety guardrails (tenant/scope isolation, prompt-version isolation, PII/secret & time-sensitive bypass, log redaction) | **Implemented & Tested locally** | Automated unit tests (`backend/tests/test_guardrails.py`) |
| Pluggable vector caches (`InMemorySemanticCache` LFU+TTL & `RedisSemanticCache` RediSearch HNSW + Entra ID) | **Implemented & Tested locally** | Automated cache & RediSearch protocol tests (`backend/tests/test_cache_backends.py`) |
| Azure OpenAI (`DefaultAzureCredential`) & direct Azure Blob Storage SDK client (`raw/`, `processed/`, `results/`) | **Implemented & Tested locally** (via mock/DI) | Ready for live Azure execution once subscription credentials & region are supplied |
| Stratified datasets (`60` validation + `120` held-out test queries across 5 required classes) & 10-metric evaluation/chart pipeline | **Implemented & Tested locally** | `data/processed/*.json` generated; `calibrate_threshold.py` & `evaluation.py` verified |
| Declarative Azure Bicep IaC (`infrastructure/main.bicep`), `cloud-init.yaml`, `Dockerfile`, load test & cleanup scripts | **Implemented** | Ready to deploy via `./scripts/deploy_azure.sh` |
| Live Azure VMSS + Managed Redis + Azure OpenAI deployment & real cloud benchmark results | **Pending Azure Testing** | Requires Azure subscription sign-in (`az login`), allowed region selection, and instructor Azure rubric confirmation |
| Optional Bonus `C1` (ACR + Container Apps live deploy) & Bonus `C2` (Azure Functions cache-audit deploy) | **Not yet deployed** (`Dockerfile` implemented) | Scheduled only after core Azure stack (`A1–B7` + `C3`) is verified live |
