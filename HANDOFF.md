# CS489 Project Handoff & Execution Playbook (`HANDOFF.md`)

**Course:** CS489 — Cloud Computing (Phase 2 submission deadline: **19 Dec 2026**)
**Project:** Semantic Caching for Reducing Cost and Latency in Cloud-Hosted LLM
**Platform:** Microsoft Azure (Azure for Students, \$100 credit, region `swedencentral`)
**Repository:** `https://github.com/lslamAdel/cs489-semantic-caching` (branch `cs489-azure`)
**Team:** Shahd Ahmed Dardir (`246719`) · Islam Adel Abdelmonem (`243033`) · Omar Osama Khalil (`241295`)

> **Instructor confirmation:** the Phase 2 rubric names AWS services (EC2, S3, IAM, VPC, ASG/ELB, CloudWatch, CloudFormation) and has a compute gate under B2. Make sure the AWS-to-Azure equivalence email was sent and answered, and confirm the 3-member roster for D2. The Phase 1 template also says "exactly 5 papers" in one place and "six papers" in two others; we analysed five, so confirm which count is expected.

---

## 1. Status (last updated 17 Dec 2026)

| Deliverable | Status | Evidence |
|---|---|---|
| Rubric analysis & AWS-to-Azure equivalence matrix | Done | `phase1_blueprint_and_rubric_matrix.md` |
| Backend (baseline + semantic cache, guardrails, tenant scoping, Entra ID auth) | Done, 11/11 tests pass | `backend/` |
| Datasets: 60 validation + 120 held-out test queries, 6 categories | Done | `data/processed/` |
| Bicep IaC + cloud-init | Done, **deployed** | `infrastructure/` |
| Live Azure stack (`rg-cs489-semcache`) | **Running** — LB `http://4.225.74.109` | `/health` returns healthy, Redis + Managed Identity |
| Threshold calibration | **Done on Azure** — τ\* = **0.66** | `experiments/results/calibration_report.json` |
| Baseline vs semantic cache benchmark (τ\* = 0.66) | **Done on Azure** | `experiments/results/`, Blob `results/latest/` |
| Static-threshold comparison run (τ = 0.86) | To do (~10 min) | Step 2 below |
| Extended analysis (CIs, break-even, hard-negative margins, sweep chart) | Script ready, run after Step 2 | `experiments/analyze_results.py` |
| Team RBAC + live autoscale evidence | To do | Steps 4–5 below |
| Portal screenshots (8) | To do | Section 4 |
| Phase 2 report + slides + defense rehearsal | To do | — |

### Measured results so far (Azure, 120 held-out queries, τ\* = 0.66)

| Metric | Baseline (no cache) | Semantic cache |
|---|---|---|
| Mean latency | 2,462 ms | 1,957 ms (**−20.5 %**) |
| LLM calls | 120 | 81 (**39 avoided, 32.5 %**) |
| Token cost | — | **−34.1 %** |
| Incorrect cache hits | — | **0 of 39** (exact 95 % upper bound ≈ 7.4 %) |
| Smoke test | 2,885 ms miss | 272 ms hit at similarity 0.991 |

Calibration (60 validation queries, sweep 0.40–0.96): incorrect hits appear at τ ≤ 0.61 (6.9 % of hits); from 0.62 to 0.66 the hit rate is flat at 43.3 % with 0 incorrect hits, so the selector took the conservative end, **0.66**. The old default 0.86 gives only 30.0 %.

---

## 2. What changed during deployment (and why) — use this in the report

| Planned | Actual | Reason (evidence) |
|---|---|---|
| `gpt-5-mini` | **`gpt-4.1-mini` (2025-04-14), GlobalStandard, 20K TPM** | Subscription quota for gpt-5-mini is 0/0 in every checked region (`InsufficientQuota`). Azure lists gpt-4.1-mini quota as `gpt4.1-mini` (no hyphen), which the original auto-detect missed — fixed. Pricing: \$0.40 / \$1.60 per 1M input/output tokens (Global). |
| `Standard_B2ats_v2` VMs | **`Standard_E2as_v5`** (2 vCPU, 16 GiB) | B2ats_v2 and B2als_v2: `ZonalAllocationFailed` (no capacity in zone). B2s: `SkuNotAvailable` for the subscription. `az vm list-skus` shows v3/v4 sizes blocked and v5+ open. |
| τ = 0.86 (literature default) | **τ\* = 0.66** | Calibrated on the validation split at ≤ 5 % incorrect hits. `text-embedding-3-small` scores paraphrases lower than older embedding models (a clear paraphrase scored 0.742 in the smoke test). |
| Redis "VolatileLFU" eviction (old docs) | **NoEviction + per-entry TTL** | RediSearch requires `NoEviction`. LFU exists only in the in-memory fallback cache. Docs corrected. |

---

## 3. Remaining steps (run in Azure Cloud Shell, from `~/cs489-semantic-caching`)

```bash
cd ~/cs489-semantic-caching
git pull
export LB_URL="http://4.225.74.109"
export AZURE_OPENAI_ENDPOINT="https://aoai-semcache-eval-ybfs7t.openai.azure.com/"
export AZURE_OPENAI_CHAT_DEPLOYMENT="gpt-4.1-mini"
export AZURE_STORAGE_ACCOUNT_URL="https://stsemcacheybfs7t.blob.core.windows.net/"
```

### Step 1 — Save telemetry and commit the measured results
```bash
curl -s -X POST "$LB_URL/api/v1/metrics/flush-to-blob" | jq .
git add experiments/results/
git commit -m "results: Azure baseline vs semantic cache (tau*=0.66, gpt-4.1-mini, E2as_v5)"
git push origin cs489-azure      # GitHub asks for a personal access token, not your password
```

### Step 2 — Static-threshold comparison (closes "no common baseline", research gap 3)
Runs its own baseline + cache pass at τ = 0.86 into a separate folder (≈ 10 min, a few cents). No `--upload-to-blob`, so `results/latest/` keeps the calibrated run.
```bash
python3 -m experiments.benchmark --api-url "$LB_URL" --threshold 0.86 \
  --output-dir experiments/results/static_tau086 --from-blob
```

### Step 3 — Extended analysis + sweep chart
```bash
python3 -m experiments.analyze_results \
  --run calibrated=experiments/results \
  --run static_0.86=experiments/results/static_tau086
# -> experiments/results/analysis.md and experiments/results/calibration_sweep.png
git add experiments/results/ && git commit -m "results: static-threshold comparison and extended analysis" && git push origin cs489-azure
```
Optional: add `--cache-infra-usd-per-hour <Redis $/h>` (from Cost Management) to get the request volume at which token savings pay for Redis. For error bars, repeat the calibrated benchmark into `--output-dir experiments/results/calibrated_r2` and add `--run calibrated_r2=...`.

### Step 4 — Team RBAC (Rubric B4)
Give Shahd and Omar `Reader`, `Storage Blob Data Reader` and `Monitoring Reader` on `rg-cs489-semcache` (commands in `docs/deployment.md`), then screenshot **Access control (IAM) → Role assignments**.

### Step 5 — Live autoscale (Rubric B6)
```bash
./scripts/autoscale_demo.sh traffic     # ~8 min of load; prints instances/zones/CPU every 30 s
./scripts/autoscale_demo.sh restore     # put the 60 % / 25 % production thresholds back
```
**Why the script lowers the CPU thresholds during the demo (20 % out / 8 % in):** the service is I/O-bound — each request mostly waits on the Azure OpenAI embedding call — so a 2-vCPU VM rarely reaches 60 % CPU. State this openly in the report: in production you would scale on request rate or latency instead. The script also raises the embedding deployment's rate limit to 150K TPM (pay-per-token, no extra cost) so the load test is not throttled.
If CPU still stays low: `./scripts/autoscale_demo.sh stress` burns CPU on instance 0 with the production 60 % threshold — label that run as synthetic.
Screenshot **VMSS → Instances** (2 instances, zones 1 and 2) and **VMSS → Scaling → Run history** while it is scaled out.

### Step 6 — Before the defense
- Rehearse `docs/demo_script.md`. Its demo commands now send `"similarity_threshold": 0.66` explicitly, because the **running** VMs still default to 0.86 (future deploys default to 0.66).
- Check the hard-negative demo query's margin in the *Closest hard negatives* table of `analysis.md`.
- `./scripts/cleanup_azure.sh start` ~5 minutes before presenting.

> **Cost guard:** VMs, Managed Redis and NAT Gateway bill hourly. Overnight: `./scripts/cleanup_azure.sh stop` (stops VMs; Redis/NAT/LB keep billing). After grading: `./scripts/cleanup_azure.sh destroy`.

---

## 4. Portal screenshots checklist

1. Resource group `rg-cs489-semcache` overview (all resources, Sweden Central).
2. VMSS **Instances** + **Scaling → Run history** (`Standard_E2as_v5`, zones 1 & 2, 1 → 2 scale-out).
3. Load Balancer **Backend pools** + **Health probes** (`:8000/health` healthy).
4. VNet **Subnets** + `nsg-app` / `nsg-admin` inbound rules (private app subnet + NAT, SSH only from a /32).
5. Storage **Containers** (`raw`, `processed`, `results`) + **Data protection** (versioning on, public access off) + uploaded results.
6. Managed Identity **Azure role assignments** (`Storage Blob Data Contributor`, `Cognitive Services OpenAI User`, `Monitoring Metrics Publisher`) + team IAM view.
7. Managed Redis overview (`Balanced_B0`, RediSearch, TLS `:10000`, access keys disabled).
8. Azure Monitor **Alerts** (`alert-high-cpu`, `alert-lb-health`) + CPU / LB metrics.

---

## 5. Defense ownership (Rubric D2)

- **Shahd — infrastructure, networking, IAM:** `infrastructure/main.bicep`, `cloud-init.yaml`, VNet/NSG/NAT, Managed Identity, autoscale (and why the demo lowers the CPU threshold).
- **Islam — backend & cache:** `orchestrator.py`, `redis_cache.py` (HNSW cosine index, composite scope key), `guardrails.py`, `llm_service.py`; the gpt-5-mini → gpt-4.1-mini and B-series → E2as_v5 decisions.
- **Omar — methodology, cost, monitoring:** `build_datasets.py`, `calibrate_threshold.py` (sweep, τ\* = 0.66), `evaluation.py`, `analyze_results.py` (CIs, break-even, hard-negative margins), `cost_calculator.py`, Azure Monitor / Blob telemetry.

---

## 6. Script reference

| Script | Purpose |
|---|---|
| `scripts/deploy_azure.sh` | Full deploy. Defaults now match the live stack (gpt-4.1-mini, E2as_v5, τ = 0.66). Overrides: `VM_SKU`, `VMSS_ZONES='["2","3"]'`, `CHAT_MODEL_NAME`, `SCALE_OUT_CPU_THRESHOLD`, `SIMILARITY_THRESHOLD`, … |
| `scripts/probe_vm_capacity.sh` | Finds VM size/zone combinations with capacity using throwaway VMs (use if a deploy hits `ZonalAllocationFailed`). |
| `scripts/autoscale_demo.sh` | `traffic` / `stress` / `restore` / `status` for the B6 autoscale evidence. |
| `scripts/load_test.py` | Duration-based concurrent load; survives individual errors; shows instance/zone split. |
| `scripts/cleanup_azure.sh` | `stop` / `start` / `destroy`. |
| `experiments/calibrate_threshold.py` | τ sweep (default 0.40–0.96) on the validation split; prints the sweep table. |
| `experiments/benchmark.py` | Baseline vs semantic cache on the test split (`--threshold`, `--output-dir`). |
| `experiments/analyze_results.py` | CIs, break-even hit rates, per-category table, hard-negative margins, `calibration_sweep.png`. |
