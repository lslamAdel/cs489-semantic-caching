# CS489 Project Handoff & Execution Playbook (`HANDOFF.md`)

**Course:** CS489 — Cloud Computing (Phase 2 submission deadline: **19 Dec 2026**)
**Project:** Semantic Caching for Reducing Cost and Latency in Cloud-Hosted LLM
**Platform:** Microsoft Azure (Azure for Students, \$100 credit, region `swedencentral`)
**Repository:** `https://github.com/lslamAdel/cs489-semantic-caching` (branch `cs489-azure`)
**Team:** Shahd Ahmed Dardir (`246719`) · Islam Adel Abdelmonem (`243033`) · Omar Osama Khalil (`241295`)

> **Instructor confirmation:** the Phase 2 rubric names AWS services (EC2, S3, IAM, VPC, ASG/ELB, CloudWatch, CloudFormation) and has a compute gate under B2. Make sure the AWS-to-Azure equivalence email was sent and answered, and confirm the 3-member roster for D2. The Phase 1 template also says "exactly 5 papers" in one place and "six papers" in two others; we analysed five, so confirm which count is expected.

---

## 1. Status (last updated 18 Dec 2026)

| Deliverable | Status | Evidence |
|---|---|---|
| Rubric analysis & AWS-to-Azure equivalence matrix | Done | `phase1_blueprint_and_rubric_matrix.md` |
| Backend (baseline + semantic cache, guardrails, tenant scoping, Entra ID auth) | Done, 11/11 tests pass | `backend/` |
| **Dataset: Quora Question Pairs (GLUE QQP)** | Pipeline ready — **build on Azure** (Step 1) | `experiments/qqp_dataset.py`, `experiments/build_datasets.py` |
| Bicep IaC + cloud-init | Done, **deployed** | `infrastructure/` |
| Live Azure stack (`rg-cs489-semcache`) | Deployed; VMs deallocated overnight | LB `http://4.225.74.109` |
| Calibration + benchmarks on QQP | **To do** (Steps 2–4, ~1 h) | will write `experiments/results/` |
| First runs on the hand-written dataset | Done, **archived** | `experiments/results/archive_synthetic_dataset/` |
| Live autoscale evidence (B6) | **Done**: scale-out 1 → 2 at 20:55, scale-in 2 → 1, 50/50 zone split, 0 errors | screenshots |
| Team RBAC (B4), dashboard + fired alert (B7), screenshots | To do | Steps 6–8 |
| Phase 2 report + slides + defense rehearsal | To do | — |

### Dataset

**Quora Question Pairs (QQP)** from the **GLUE benchmark** (Wang et al., ICLR 2019; original release Iyer, Dandekar & Csernai, 2017), labelled validation split: `nyu-mll/glue`, file `qqp/validation-00000-of-00001.parquet` on Hugging Face (~40k labelled pairs). Also used by our Phase 1 papers P3 (Gill et al.) and P5 (Biton & Friedman).

- **Sampling (seed 489, deterministic):** 200 pairs for calibration and 120 disjoint pairs for testing, each 50 % duplicate / 50 % not duplicate. Each question is 15–220 characters and is used at most once across both splits. The SHA-256 of the source file is recorded in `data/raw/qqp_sample_pairs.json`.
- **How a pair becomes traffic:** q1 arrives first (`canonical_seed`), and q2 arrives later at a random point in the stream. A *duplicate* q2 is a `paraphrase` and should hit. A *not-duplicate* q2 is a `hard_negative_near_miss` and should miss; Quora's non-duplicates are topically related, so they are natural near-misses.
- **Correctness:** a hit is correct only if the cached entry has the same `intent_id`. Any other hit counts as an error, which makes the error rate conservative.
- **Limitations to state:** balanced 50/50 (QQP's natural duplicate rate is about 37 %); no exact repeats and no time-sensitive/PII queries (guardrails are covered by unit tests and the live demo); English Quora questions only; QQP labels contain some noise.

### First results (hand-written dataset, now archived)

On the earlier 180-query team-written set: calibrated τ\* = 0.66 gave 32.5 % hits, 0 of 39 wrong, −20.5 % mean latency [95 % CI 4.6, 35.3] and −34.1 % token cost. A static τ = 0.86 gave 16.7 % hits and no significant latency change. The report should use the **QQP results**; mention these only as a preliminary run, if at all.

---

## 2. What changed during deployment (and why) — use this in the report

| Planned | Actual | Reason (evidence) |
|---|---|---|
| `gpt-5-mini` | **`gpt-4.1-mini` (2025-04-14), GlobalStandard, 20K TPM** | Subscription quota for gpt-5-mini is 0/0 in every checked region (`InsufficientQuota`). Azure lists gpt-4.1-mini quota as `gpt4.1-mini` (no hyphen), which the original auto-detect missed — fixed. Pricing: \$0.40 / \$1.60 per 1M input/output tokens (Global). |
| `Standard_B2ats_v2` VMs | **`Standard_E2as_v5`** (2 vCPU, 16 GiB) | B2ats_v2 and B2als_v2: `ZonalAllocationFailed` (no capacity in zone). B2s: `SkuNotAvailable` for the subscription. `az vm list-skus` shows v3/v4 sizes blocked and v5+ open. |
| τ = 0.86 (literature default) | **τ\* calibrated on the QQP validation split** | Chosen at ≤ 5 % incorrect hits instead of carried over from the literature. On the first (hand-written) dataset this gave 0.66, and every accepted paraphrase scored below 0.86. |
| Hand-written query set | **Quora Question Pairs (GLUE QQP)** | A public, widely cited dataset with human-written paraphrases and labelled near-misses replaced the team-written set; the first results are archived. |
| Redis "VolatileLFU" eviction (old docs) | **NoEviction + per-entry TTL** | RediSearch requires `NoEviction`. LFU exists only in the in-memory fallback cache. Docs corrected. |

---

## 3. Remaining steps (Azure Cloud Shell, from `~/cs489-semantic-caching`)

```bash
cd ~/cs489-semantic-caching
./scripts/cleanup_azure.sh start            # VMs back in ~90 s
git pull
pip install --user -r requirements.txt      # adds pyarrow for the QQP parquet
export LB_URL="http://4.225.74.109"
export AZURE_OPENAI_ENDPOINT="https://aoai-semcache-eval-ybfs7t.openai.azure.com/"
export AZURE_OPENAI_CHAT_DEPLOYMENT="gpt-4.1-mini"
export AZURE_STORAGE_ACCOUNT_URL="https://stsemcacheybfs7t.blob.core.windows.net/"
```

### Step 1 — Build the QQP datasets and upload them to Blob (B3)
```bash
python3 -m experiments.build_datasets --upload-to-blob
```
This downloads the GLUE QQP parquet, writes `data/raw/qqp_sample_pairs.json` plus the two streams in `data/processed/`, and uploads the parquet and JSON files to Blob `raw/` and `processed/`.

### Step 2 — Calibrate τ\* on the QQP validation stream (~3 min, embeddings only)
```bash
python3 -m experiments.calibrate_threshold --from-blob
```
It prints the full sweep (0.40–0.99) and the selected τ\*. If it prints a **WARNING** that no threshold meets the 5 % error limit, stop and paste the output before continuing.

### Step 3 — Benchmarks on the QQP test stream (~25 min each)
```bash
python3 -m experiments.benchmark --api-url "$LB_URL" --from-blob --upload-to-blob
python3 -m experiments.benchmark --api-url "$LB_URL" --threshold 0.86 \
  --output-dir experiments/results/static_tau086 --from-blob
```

### Step 4 — Analysis, sweep chart and demo picks, then commit
```bash
python3 -m experiments.analyze_results --run calibrated=experiments/results --run static_0.86=experiments/results/static_tau086
curl -s -X POST "$LB_URL/api/v1/metrics/flush-to-blob" | jq .
git add data/ experiments/results/
git commit -m "results: GLUE QQP calibration + calibrated vs static vs no-cache benchmarks"
git push origin cs489-azure
```
This writes `analysis.md`, `calibration_sweep.png`, `breakeven_hit_rate.png` (when the cache pays off) and `demo_candidates.json`. The demo (`docs/demo_script.md`) reads τ\* and its example questions from these files automatically.

### Step 5 — B7: alert firing (~15 min, can run while you take screenshots)
```bash
./scripts/autoscale_demo.sh stress
```
This burns CPU on the remaining VM at the production 60 % threshold: `alert-high-cpu` fires (you get an email) and the scale set scales out. Screenshot *Monitor → Alerts → Fired*. Label the run as synthetic load.

### Step 6 — B7: dashboard and log query
In *Monitor → Dashboards*, create one and pin VMSS CPU, load-balancer health, and Application Insights request count and duration. In Application Insights → *Logs*, run `traces | where message has "Semantic" | take 20` and screenshot the result.

### Step 7 — B4: team accounts (so Shahd and Omar can verify and test)
They join as **guest users** with their personal emails (no Azure subscription needed):
```bash
./scripts/grant_team_access.sh --invite <shahd_personal_email> <omar_personal_email>
```
This gives them Reader on the resource group, Virtual Machine Contributor on the scale set (start/stop VMs), Cognitive Services OpenAI User (to run calibration) and Storage Blob Data Contributor (datasets and results). The script sends the invitation emails and assigns the roles at once; their access starts when they accept. If the invitation is refused (directory policy), invite them in *Microsoft Entra ID → Users → New user → Invite external user* and run the script again without `--invite`. Send them `docs/team_guide.md`. Screenshot the role table the script prints (B4). After grading: `./scripts/grant_team_access.sh --revoke ...`.

### Step 8 — Remaining screenshots (Section 4), then `./scripts/cleanup_azure.sh stop`

### Before the defense
Rehearse `docs/demo_script.md` once (`./scripts/cleanup_azure.sh start` about 5 minutes before presenting).

> **Cost guard:** VMs, Managed Redis and NAT Gateway bill hourly. `./scripts/cleanup_azure.sh stop` stops the VMs only. After grading: `./scripts/cleanup_azure.sh destroy`.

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
- **Omar — methodology, cost, monitoring:** `qqp_dataset.py` + `build_datasets.py` (GLUE QQP sampling and streams), `calibrate_threshold.py` (sweep, τ\*), `evaluation.py`, `analyze_results.py` (CIs, break-even, hard-negative margins), `cost_calculator.py`, Azure Monitor / Blob telemetry.

---

## 6. Script reference

| Script | Purpose |
|---|---|
| `scripts/deploy_azure.sh` | Full deploy. Defaults now match the live stack (gpt-4.1-mini, E2as_v5). After the QQP calibration, redeploys can pass `SIMILARITY_THRESHOLD=<τ*>`. Overrides: `VM_SKU`, `VMSS_ZONES='["2","3"]'`, `CHAT_MODEL_NAME`, `SCALE_OUT_CPU_THRESHOLD`, `SIMILARITY_THRESHOLD`, … |
| `scripts/probe_vm_capacity.sh` | Finds VM size/zone combinations with capacity using throwaway VMs (use if a deploy hits `ZonalAllocationFailed`). |
| `scripts/autoscale_demo.sh` | `traffic` / `stress` / `restore` / `status` for the B6 autoscale evidence. |
| `scripts/load_test.py` | Duration-based concurrent load; survives individual errors; shows instance/zone split. |
| `scripts/cleanup_azure.sh` | `stop` / `start` / `destroy`. |
| `scripts/grant_team_access.sh` | Least-privilege roles for teammates (`--revoke` to remove). |
| `experiments/build_datasets.py` | Builds the QQP datasets (default) or the old set with `--source synthetic`; `--upload-to-blob`. |
| `experiments/calibrate_threshold.py` | τ sweep (default 0.40–0.99) on the validation split; prints the sweep table and warns if no τ meets the error limit. |
| `experiments/benchmark.py` | Baseline vs semantic cache on the test split (`--threshold`, `--output-dir`). |
| `experiments/analyze_results.py` | CIs, break-even hit rates, per-category table, hard-negative margins, `calibration_sweep.png`, `demo_candidates.json`. |
