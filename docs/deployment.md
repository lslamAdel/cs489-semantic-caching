# Reproducible Azure Deployment & Evidence Capture Guide

## 1. Prerequisites

1. **Azure CLI (`>= 2.65`) + Bicep CLI:**
   ```bash
   az version
   az bicep version
   az login
   ```
2. **Check Your Subscription's Allowed Regions & Quotas (Critical for Azure for Students):**
   ```bash
   # Check if an 'Allowed resource deployment regions' policy applies to your subscription:
   az policy assignment list --query "[].{Name:displayName, Parameters:parameters}" -o json

   # Check vCPU quota for Basv2 / BS VM families in candidate regions (e.g., swedencentral, eastus2, italynorth):
   az vm list-usage --location swedencentral -o table | grep -E "Standard Basv2|Standard BS|Total Regional"
   ```
3. **Push This Repository to Your Team GitHub Repo** so `cloud-init` on the VMSS instances can clone it automatically during boot (or `scp` / `az vmss run-command` if using a private repo).

---

## 2. Per-Member IAM / Entra ID Setup (Rubric `B4`: One Account Per Member)

Ensure all three team members have individual accounts in the subscription/Resource Group with scoped RBAC (never share one login!):

```bash
RG_ID="$(az group show -n rg-cs489-semcache --query id -o tsv)"

# Assign Contributor + Monitoring Reader scoped ONLY to rg-cs489-semcache (not full subscription Owner)
for MEMBER_UPN in \
  "shahd_email@domain" \
  "islam_email@domain" \
  "omar_email@domain"; do
  az role assignment create \
    --assignee "${MEMBER_UPN}" \
    --role "Contributor" \
    --scope "${RG_ID}"
done

# Export verifiable RBAC evidence table for the report:
az role assignment list --resource-group rg-cs489-semcache --output table
```

---

## 3. Deploy the Full Stack via Azure Bicep (Rubric `C3` + `B1–B7`)

```bash
chmod +x scripts/deploy_azure.sh scripts/cleanup_azure.sh

export RESOURCE_GROUP="rg-cs489-semcache"
export AZURE_LOCATION="swedencentral"   # Or eastus2 / italynorth / francecentral per your quota
export VM_SKU="Standard_B2ats_v2"       # Fallback: Standard_B2s or Standard_B1ms
export REPO_GIT_URL="https://github.com/<your-username>/semantic-caching-project.git"
export ALERT_EMAIL="<your-university-email>"

./scripts/deploy_azure.sh
```

> **Provisioning Time Note:** Azure Managed Redis (`Balanced_B0`) typically takes **15–20 minutes** to finish creating. Once `deploy_azure.sh` prints `Load Balancer URL: http://<LB_IP>`, wait ~2 minutes for `cloud-init` to finish installing dependencies on the Ubuntu 24.04 VMSS instances, then verify:
> ```bash
> curl -s http://<LB_IP>/health | jq .
> ```
> Run that command 4–5 times and observe `instance_name` and `availability_zone` alternating between Zone `"1"` and Zone `"2"`!

---

## 4. Run Threshold Calibration, Controlled Benchmark & Autoscale Test on Azure

To satisfy **`B2` (workload runs on cloud compute)**, execute the calibration and benchmark either directly from one of the Azure VMSS instances (via `az vmss run-command invoke` or internal jump SSH) or against the deployed Azure Load Balancer endpoint while the backend computes embeddings, Redis vector lookups, Azure OpenAI completions, and Blob Storage writes on the VMSS:

```bash
# 1. Calibrate similarity threshold tau* on the 60-query validation split from Azure Blob Storage
export AZURE_OPENAI_ENDPOINT="https://<your-aoai-name>.openai.azure.com/"
export AZURE_STORAGE_ACCOUNT_URL="https://<your-storage>.blob.core.windows.net"
python3 -m experiments.calibrate_threshold --from-blob

# 2. Run matched Approach A (Baseline) vs Approach B (Semantic Cache) on the 120-query held-out test set
#    and upload all raw JSONL logs, CSV/MD tables, and 4 PNG charts directly to Azure Blob Storage `results/`
python3 -m experiments.benchmark \
  --api-url "http://<LB_IP>" \
  --from-blob \
  --upload-to-blob

# 3. Flush backend instance telemetry directly to Azure Blob Storage `results/telemetry/`
curl -X POST "http://<LB_IP>/api/v1/metrics/flush-to-blob" | jq .

# 4. Trigger & record concurrent Multi-AZ Load Balancing + Autoscale activity (Rubric B6)
python3 scripts/load_test.py --api-url "http://<LB_IP>" --concurrency 20 --requests 300
```

---

## 5. Required Azure Portal Screenshots & Log Evidence Checklist

Capture and save these exact screenshots for your Phase 2 Report and Presentation slides:

| Rubric Item | Exact Screenshot / Log to Capture from Azure Portal or CLI |
|---|---|
| **`B1` Architecture** | Resource Group **Resource Visualizer** graph matching `docs/architecture.md` (Region + resource names visible). |
| **`B2` Compute Gate** | 1) VMSS **Overview & Instances** blade showing `Standard_B2ats_v2`, Ubuntu 24.04 LTS image, OS Managed Disk (32 GiB Standard SSD), and status `Running` across Zones 1 & 2.<br/>2) `/var/log/cloud-init-output.log` and `systemctl status semantic-cache.service` output.<br/>3) Screenshot showing VMSS `Deallocated` when idle (`./scripts/cleanup_azure.sh stop`). |
| **`B3` Storage** | 1) Storage Account **Configuration** blade showing `Allow Blob anonymous access: Disabled` and **Data protection** showing `Blob versioning: Enabled` and `Hot` tier.<br/>2) **Containers** blade showing `raw/`, `processed/`, and `results/` populated with dataset JSONs, `baseline_results.jsonl`, `semantic_cache_results.jsonl`, `comparison_table.csv`, and PNG charts. |
| **`B4` IAM & Security** | 1) Resource Group **Access control (IAM) -> Role assignments** showing all 3 team members' individual Entra ID accounts + User-Assigned Managed Identity (`id-semcache-*`) with narrow roles (`Storage Blob Data Contributor`, `Cognitive Services OpenAI User`, `Monitoring Metrics Publisher`).<br/>2) Azure OpenAI / Managed Redis screen showing local key auth disabled. |
| **`B5` Networking** | 1) VNet **Subnets** blade showing `snet-public-admin` (`10.48.1.0/24`), `snet-private-app` (`10.48.2.0/24` with NAT Gateway attached & no VM public IPs), and `snet-private-data` (`10.48.3.0/24`).<br/>2) `nsg-admin` and `nsg-app` **Inbound security rules** proving SSH `0.0.0.0/0` is denied and only TCP `8000` from Load Balancer reaches `snet-private-app`. |
| **`B6` Scalability** | 1) Load Balancer **Backend pools** & **Health probes** showing instances healthy in **Zone 1** and **Zone 2**.<br/>2) VMSS **Scaling** blade showing `CpuDrivenAutoscaleProfile` + **Run history / Activity log** showing scale-out event under load + `scripts/load_test.py` terminal output. |
| **`B7` Monitoring** | 1) **Azure Portal Dashboard** pinning VMSS CPU %, Load Balancer data path availability, Application Insights request latency, and Redis cache hits.<br/>2) **Log Analytics** KQL query showing FastAPI `Semantic HIT` / `Semantic MISS` / `Cache bypassed` logs.<br/>3) **Alerts -> Alert rules** showing `alert-high-cpu-*` and `alert-lb-health-*` enabled. |
| **`C3` Bicep IaC** | Resource Group **Deployments** blade showing `main` Bicep deployment `Succeeded` with duration, timestamp, and outputs. |

---

## 6. Cost Cleanup Instructions (Do Not Skip!)

- **Every evening while working on the report:**
  ```bash
  ./scripts/cleanup_azure.sh stop
  ```
- **Immediately after final presentation & grade confirmation:**
  ```bash
  ./scripts/cleanup_azure.sh destroy
  ```
