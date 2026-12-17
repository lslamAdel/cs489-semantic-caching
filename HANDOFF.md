# CS489 Project Handoff & Execution Playbook (`HANDOFF.md`)

**Course:** CS489 — Cloud Computing (Phase 2 Submission Deadline: **19 Dec 2026**)  
**Project Title:** Semantic Caching for Reducing Cost and Latency in Cloud-Hosted LLM  
**Target Platform:** Microsoft Azure (Azure for Students — \$100 Credit)  
**Team Members:**
- Shahd Ahmed Dardir (`246719`)
- Islam Adel Abdelmonem (`243033`)
- Omar Osama Khalil (`241295`)

---

## 1. Honest Implementation & Verification Status

| Component / Deliverable | Current Status | Evidence Location |
|---|---|---|
| Rubric analysis, AWS-to-Azure risk matrix & instructor approval email | **Completed** | `phase1_blueprint_and_rubric_matrix.md` |
| FastAPI backend (`baseline` + `semantic_cache` + `redis`/`memory` + guardrails + Entra ID auth) | **Tested locally (11/11 tests pass, `ruff` clean)** | `backend/app/`, `backend/tests/` |
| Reproducible validation (60 queries) & held-out test (120 queries) datasets | **Tested locally** | `experiments/build_datasets.py`, `data/` |
| Threshold calibration (`tau` sweep) & 10-metric evaluation + 4-chart generator | **Implemented & unit-verified** | `experiments/calibrate_threshold.py`, `experiments/benchmark.py`, `experiments/evaluation.py` |
| Declarative Azure Bicep IaC (`main.bicep` + `cloud-init.yaml`) | **Implemented (ready for Cloud Shell deploy)** | `infrastructure/main.bicep`, `infrastructure/cloud-init.yaml` |
| Live Azure deployment (VMSS across 2 AZs, Standard LB, VNet/NSG/NAT, Blob, Managed Redis, Azure OpenAI, Monitor) | **In Progress (Cloud Shell Preflight active)** | Run `./scripts/deploy_azure.sh` |
| Real Azure experiment execution & measured tables/charts | **Pending live Azure endpoint** | Outputs to `experiments/results/` & Blob `results/` |
| Final Phase 2 Report (on official template) & Slide Deck | **Pending live Azure metrics + Phase 2 template** | `docs/` |

---

## 2. Immediate Next Steps (Phase 3 -> Phase 5)

### Step A — Connect GitHub & Clone into Azure Cloud Shell
1. Connect the GitHub plugin in chat so the repository is pushed directly to your GitHub account (satisfying Rubric **D1**).
2. In **Azure Cloud Shell (Bash)** (`https://shell.azure.com`), clone the repository:
   ```bash
   git clone https://github.com/<YOUR_GITHUB_USER>/<YOUR_REPO_NAME>.git
   cd <YOUR_REPO_NAME>
   ```

### Step B — Fast 10-Second Quota Check & Azure Deployment
1. Run the parallelized preflight script (~10 seconds):
   ```bash
   ./scripts/preflight_azure_student.sh
   ```
2. Export the verified region and VM SKU (for example, `swedencentral` confirmed `Standard_B2ats_v2` across Zones `1, 2, 3` with `0/4` vCPUs used; or `francecentral`/`uksouth`/`eastus2` if `Standard_B1ms` 1-vCPU is unrestricted so 2->3 autoscale fits 3/4 vCPUs):
   ```bash
   export AZURE_LOCATION="swedencentral"
   export OPENAI_LOCATION="swedencentral"
   export VM_SKU="Standard_B2ats_v2"
   export VMSS_MIN_INSTANCES="1"   # Use 1->2 for 2-vCPU SKUs under 4-vCPU cap, or 2->3 for 1-vCPU Standard_B1ms
   export VMSS_MAX_INSTANCES="2"
   export ALERT_EMAIL="your.university.email@edu.eg"
   ./scripts/deploy_azure.sh
   ```
   *(Cost note: Azure Managed Redis `Balanced_B0` is ~\$0.018/hr, NAT Gateway is ~\$0.045/hr, and `Standard_B2ats_v2` is ~\$0.0094/hr/VM. Run `./scripts/cleanup_azure.sh stop` overnight to deallocate VMSS compute when idle.)*

### Step C — Grant Individual RBAC Access to All 3 Team Members (Rubric B4)
Follow `docs/deployment.md` Section 3 to assign least-privilege roles (`Reader` + `Storage Blob Data Reader` / `Monitoring Reader`) to Shahd, Islam, and Omar's individual Entra ID accounts so nobody shares root credentials.

### Step D — Execute Threshold Calibration, Baseline vs. Proposed Benchmark & Autoscale Test (Phase 4)
From Cloud Shell or local Python venv against the deployed Azure Load Balancer URL (`export LB_URL="http://<LOAD_BALANCER_PUBLIC_IP>"`):
```bash
pip install -r requirements.txt

# 1. Calibrate similarity threshold tau* on validation split (60 queries) read from Azure Blob
python3 -m experiments.calibrate_threshold --endpoint "$LB_URL" --from-blob --max-error-rate 0.05

# 2. Run controlled Baseline (Approach A) vs Semantic Cache (Approach B) on 120 held-out test queries
#    and upload CSV/Markdown/PNG artifacts directly to Azure Blob `results/`
python3 -m experiments.benchmark --endpoint "$LB_URL" --threshold 0.86 --from-blob --upload-to-blob

# 3. Flush backend telemetry JSONL to Azure Blob Storage
curl -X POST "$LB_URL/api/v1/metrics/flush-to-blob"

# 4. Trigger CPU load test to demonstrate live VMSS Autoscale scale-out & Azure Monitor alert
python3 scripts/load_test.py --endpoint "$LB_URL" --concurrency 25 --duration 240
```

### Step E — Capture Portal Screenshots & Finalize Report/Slides (Phase 5)
1. Capture the 9 Azure Portal screenshots listed in `docs/deployment.md` Section 6.
2. Commit `experiments/results/` (tables + 4 PNG charts) to GitHub.
3. Upload the official CS489 Phase 2 Report Template if available so we populate the exact measured Azure numbers into your final report and presentation deck.

---

## 3. Live Defense Role Split (Rubric D2 — All Members Must Defend Code & Infra)

- **Member 1 (Shahd — Cloud Infrastructure, Networking & Security):** `infrastructure/main.bicep`, `infrastructure/cloud-init.yaml`, VNet/public-private subnets/NSGs/NAT Gateway, Managed Identity + Entra ID RBAC (`disableLocalAuth: true`, `accessKeysAuthentication: 'Disabled'`), VMSS Multi-AZ & Autoscale.
- **Member 2 (Islam — Backend Architecture & Vector Semantic Cache):** `backend/app/services/orchestrator.py`, `backend/app/cache/redis_cache.py` (RediSearch HNSW `FLOAT32` cosine index, `build_scope_key` tenant/model/prompt isolation), `backend/app/services/guardrails.py` (temporal/PII bypass), `backend/app/services/llm_service.py`.
- **Member 3 (Omar — Experimental Methodology, Cost Modeling & Observability):** `experiments/build_datasets.py`, `experiments/calibrate_threshold.py` (validation $\tau^*$ vs held-out test split), `experiments/evaluation.py` (10 metrics: mean/median/P95 latency, hit rate, avoided calls, input/output tokens, API cost savings, quality, false-positive rate), Azure Monitor alerts & Blob telemetry.
