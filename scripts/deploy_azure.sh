#!/usr/bin/env bash
# ==============================================================================
# Reproducible Azure Infrastructure, Code Bundle & Dataset Deployment Script
# Tailored for Azure for Students ($100 Credit)
#
# Zero-config usage in Azure Cloud Shell:
#   ./scripts/deploy_azure.sh
# ==============================================================================
set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-rg-cs489-semcache}"
AZURE_LOCATION="${AZURE_LOCATION:-swedencentral}"
OPENAI_LOCATION="${OPENAI_LOCATION:-}"
VM_SKU="${VM_SKU:-Standard_E2as_v5}"
# Standard_E2as_v5 (2 vCPU, 16 GiB) uses 2 vCPUs/VM; 1->2 autoscale across Zones 1 & 2 fits inside the 4-vCPU student cap.
# (B2ats_v2 / B2als_v2 hit ZonalAllocationFailed and B2s is NotAvailableForSubscription in swedencentral, Dec 2026.)
SCALE_OUT_CPU_THRESHOLD="${SCALE_OUT_CPU_THRESHOLD:-60}"
SCALE_IN_CPU_THRESHOLD="${SCALE_IN_CPU_THRESHOLD:-25}"
# Default tau served by the API. Benchmarks and the demo send tau* per request; on redeploy pass
# SIMILARITY_THRESHOLD=$(jq .selected_threshold experiments/results/calibration_report.json)
SIMILARITY_THRESHOLD="${SIMILARITY_THRESHOLD:-0.66}"
VMSS_MIN_INSTANCES="${VMSS_MIN_INSTANCES:-1}"
VMSS_MAX_INSTANCES="${VMSS_MAX_INSTANCES:-2}"
# JSON array of zones for the VM Scale Set only, e.g. '["2","3"]' or '[]' (regional). Empty = Bicep default ["1","2"].
VMSS_ZONES="${VMSS_ZONES:-}"
CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-}"
CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-}"
CHAT_MODEL_SKU="${CHAT_MODEL_SKU:-GlobalStandard}"
CHAT_CAPACITY_TPM="${CHAT_CAPACITY_TPM:-20}"
EMBEDDING_MODEL_VERSION="${EMBEDDING_MODEL_VERSION:-1}"
EMBEDDING_MODEL_SKU="${EMBEDDING_MODEL_SKU:-GlobalStandard}"
EMBEDDING_CAPACITY_TPM="${EMBEDDING_CAPACITY_TPM:-20}"
DEPLOY_MANAGED_REDIS="${DEPLOY_MANAGED_REDIS:-true}"
DEPLOY_AZURE_OPENAI="${DEPLOY_AZURE_OPENAI:-true}"
EXISTING_OPENAI_ENDPOINT="${EXISTING_OPENAI_ENDPOINT:-}"
ENABLE_NAT_GATEWAY="${ENABLE_NAT_GATEWAY:-true}"
REPO_GIT_URL="${REPO_GIT_URL:-https://github.com/lslamAdel/cs489-semantic-caching.git}"
ALERT_EMAIL="${ALERT_EMAIL:-}"
SSH_KEY_PATH="${SSH_KEY_PATH:-$HOME/.ssh/id_ed25519.pub}"

# Default alert email to signed-in student email if valid, else fallback
if [[ -z "${ALERT_EMAIL}" ]]; then
  DETECTED_EMAIL="$(az account show --query user.name -o tsv 2>/dev/null || true)"
  if [[ "${DETECTED_EMAIL}" == *"@"* ]]; then
    ALERT_EMAIL="${DETECTED_EMAIL}"
  else
    ALERT_EMAIL="student@university.edu"
  fi
fi

# Auto-detect active (non-deprecated!) Azure OpenAI model, version, and SKU from live ARM catalog + quota
if [[ "${DEPLOY_AZURE_OPENAI}" == "true" && ( -z "${OPENAI_LOCATION}" || -z "${CHAT_MODEL_NAME}" ) ]]; then
  echo "[0/6] Auto-detecting active (non-deprecated) Azure OpenAI model & quota..."
  CANDIDATE_AOAI_LOCS=("${AZURE_LOCATION}" "swedencentral" "eastus2" "francecentral" "uksouth")
  SELECTED_ENV=""

  for LOC in "${CANDIDATE_AOAI_LOCS[@]}"; do
    [[ -z "${LOC}" ]] && continue
    az cognitiveservices model list --location "${LOC}" -o json > /tmp/aoai_models.json 2>/dev/null || echo "[]" > /tmp/aoai_models.json
    az cognitiveservices usage list --location "${LOC}" -o json > /tmp/aoai_usage.json 2>/dev/null || echo "[]" > /tmp/aoai_usage.json

    SELECTED_ENV="$(python3 - "${LOC}" << 'PYEOF'
import datetime as dt
import json
import sys

loc = sys.argv[1]
try:
    models = json.load(open("/tmp/aoai_models.json"))
    usages = json.load(open("/tmp/aoai_usage.json"))
except Exception:
    sys.exit(0)

if not models or not usages:
    sys.exit(0)

now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
free_quota: dict[str, int] = {}
for u in usages:
    name = (u.get("name") or {}).get("value") or ""
    limit = float(u.get("limit") or 0)
    curr = float(u.get("currentValue") or 0)
    free_quota[name] = int(max(0.0, limit - curr))

def is_active_model(entry: dict) -> bool:
    if entry.get("kind") not in (None, "OpenAI", "AIServices"):
        return False
    m = entry.get("model") or {}
    if m.get("format") != "OpenAI":
        return False
    status = (m.get("lifecycleStatus") or "").strip()
    if status in ("Deprecated", "Deprecating", "Retired", "Legacy"):
        return False
    if status and status not in ("GenerallyAvailable", "Stable"):
        return False
    dep_inf = ((m.get("deprecation") or {}).get("inference") or "").strip()
    if dep_inf and dep_inf <= now_iso:
        return False
    return True

active = [e["model"] for e in models if is_active_model(e)]

# 1. Pick active text-embedding-3-small
emb_candidates = [m for m in active if m.get("name") == "text-embedding-3-small"]
emb_choice = None
for m in sorted(emb_candidates, key=lambda x: str(x.get("version", "")), reverse=True):
    sku_names = {
        s.get("name")
        for s in (m.get("skus") or [])
        if not (s.get("deprecationDate") and str(s.get("deprecationDate")) <= now_iso)
    }
    for pref_sku in ("GlobalStandard", "DataZoneStandard", "Standard"):
        free = free_quota.get(f"OpenAI.{pref_sku}.text-embedding-3-small", 0)
        if pref_sku in sku_names and free >= 1:
            emb_choice = (str(m.get("version") or "1"), pref_sku, min(20, free))
            break
    if emb_choice:
        break

if not emb_choice:
    sys.exit(0)

# 2. Pick active non-deprecated chat model (preferring GPT-5 mini / nano / 5.4-mini on GlobalStandard/DataZoneStandard)
preferred_names = [
    "gpt-4.1-mini",  # model used for the measured CS489 results (keeps team re-deploys comparable)
    "gpt-5-mini",
    "gpt-5-nano",
    "gpt-5.4-mini",
    "gpt-5.4-nano",
    "gpt-5.6-luna",
    "gpt-6-luna",
    "gpt-5.1",
    "gpt-5",
    "gpt-4.1-nano",
    "gpt-4o-mini",
]
chat_choice = None

def try_pick_chat(m: dict):
    mname = m.get("name") or ""
    mver = str(m.get("version") or "")
    sku_names = {
        s.get("name")
        for s in (m.get("skus") or [])
        if not (s.get("deprecationDate") and str(s.get("deprecationDate")) <= now_iso)
    }
    # Never pick retired Regional 'Standard' for chat models
    # Azure names some quotas without the hyphen (model 'gpt-4.1-mini' -> quota 'gpt4.1-mini')
    quota_names = {mname, mname.replace("gpt-4.1", "gpt4.1")}
    for pref_sku in ("GlobalStandard", "DataZoneStandard"):
        free = max(free_quota.get(f"OpenAI.{pref_sku}.{q}", 0) for q in quota_names)
        if pref_sku in sku_names and free >= 1:
            return (mname, mver, pref_sku, min(20, free))
    return None

for pname in preferred_names:
    matching = [m for m in active if m.get("name") == pname]
    for m in sorted(matching, key=lambda x: str(x.get("version", "")), reverse=True):
        picked = try_pick_chat(m)
        if picked:
            chat_choice = picked
            break
    if chat_choice:
        break

if not chat_choice:
    # Fallback: any active OpenAI chatCompletion model with quota
    for m in sorted(active, key=lambda x: str(x.get("version", "")), reverse=True):
        caps = m.get("capabilities") or {}
        mname = str(m.get("name") or "")
        if str(caps.get("chatCompletion", "")).lower() == "true" and "embedding" not in mname and "audio" not in mname and "realtime" not in mname:
            picked = try_pick_chat(m)
            if picked:
                chat_choice = picked
                break

if chat_choice:
    cname, cver, csku, ccap = chat_choice
    ever, esku, ecap = emb_choice
    print(f"{loc}|{cname}|{cver}|{csku}|{ccap}|{ever}|{esku}|{ecap}")
PYEOF
    )"
    if [[ -n "${SELECTED_ENV}" ]]; then
      IFS='|' read -r SEL_LOC SEL_CNAME SEL_CVER SEL_CSKU SEL_CCAP SEL_EVER SEL_ESKU SEL_ECAP <<< "${SELECTED_ENV}"
      OPENAI_LOCATION="${OPENAI_LOCATION:-$SEL_LOC}"
      CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-$SEL_CNAME}"
      CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-$SEL_CVER}"
      CHAT_MODEL_SKU="${SEL_CSKU}"
      CHAT_CAPACITY_TPM="${SEL_CCAP}"
      EMBEDDING_MODEL_VERSION="${SEL_EVER}"
      EMBEDDING_MODEL_SKU="${SEL_ESKU}"
      EMBEDDING_CAPACITY_TPM="${SEL_ECAP}"
      break
    fi
  done
  rm -f /tmp/aoai_models.json /tmp/aoai_usage.json

  if [[ -z "${SELECTED_ENV}" ]]; then
    echo "[ERROR] No region in (${CANDIDATE_AOAI_LOCS[*]}) has free quota for BOTH an active chat model"
    echo "        and text-embedding-3-small. Non-zero Azure OpenAI quotas on this subscription:"
    for LOC in "${CANDIDATE_AOAI_LOCS[@]}"; do
      [[ -z "${LOC}" ]] && continue
      echo "  --- ${LOC}"
      az cognitiveservices usage list --location "${LOC}" \
        --query "[?starts_with(name.value,'OpenAI.') && limit > \`0\`].{quota:name.value, limit:limit, used:currentValue}" \
        -o table 2>/dev/null || true
    done
    echo "        Re-run with explicit overrides, e.g.:"
    echo "        OPENAI_LOCATION=<region> CHAT_MODEL_NAME=<model> CHAT_MODEL_VERSION=<ver> CHAT_MODEL_SKU=<sku> CHAT_CAPACITY_TPM=<n> ./scripts/deploy_azure.sh"
    exit 1
  fi

  echo "      Selected OpenAI Region : ${OPENAI_LOCATION}"
  echo "      Selected Chat Model    : ${CHAT_MODEL_NAME} (${CHAT_MODEL_VERSION}, ${CHAT_MODEL_SKU}, ${CHAT_CAPACITY_TPM}K TPM)"
  echo "      Selected Embedding SKU : text-embedding-3-small (v${EMBEDDING_MODEL_VERSION}, ${EMBEDDING_MODEL_SKU}, ${EMBEDDING_CAPACITY_TPM}K TPM)"
else
  OPENAI_LOCATION="${OPENAI_LOCATION:-$AZURE_LOCATION}"
  CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-gpt-4.1-mini}"
  CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-2025-04-14}"
fi

if [[ ! -f "${SSH_KEY_PATH}" ]]; then
  echo "[INFO] Generating dedicated SSH ED25519 key pair at ${SSH_KEY_PATH%.pub}..."
  mkdir -p "$(dirname "${SSH_KEY_PATH}")"
  ssh-keygen -t ed25519 -f "${SSH_KEY_PATH%.pub}" -N "" -C "cs489-semcache"
fi
SSH_PUB_KEY="$(cat "${SSH_KEY_PATH}")"

# Detect caller's current IPv4/32 for least-privilege NSG rule (no 0.0.0.0/0 SSH!)
RAW_IP="$(curl -fsSL https://api.ipify.org 2>/dev/null || curl -fsSL https://ifconfig.me 2>/dev/null)"
MY_IP="${RAW_IP}/32"
echo "[INFO] Restricting admin subnet SSH NSG rule strictly to ${MY_IP}"

echo "[1/6] Creating Resource Group '${RESOURCE_GROUP}' in '${AZURE_LOCATION}'..."
az group create --name "${RESOURCE_GROUP}" --location "${AZURE_LOCATION}" --output table

run_bicep_deploy() {
  local redis_flag="$1"
  local extra_params=()
  [[ -n "${VMSS_ZONES}" ]] && extra_params+=("vmssZones=${VMSS_ZONES}")
  extra_params+=("scaleOutCpuThreshold=${SCALE_OUT_CPU_THRESHOLD}" "scaleInCpuThreshold=${SCALE_IN_CPU_THRESHOLD}" "similarityThreshold=${SIMILARITY_THRESHOLD}")
  az deployment group create \
    --name "semcache-deploy" \
    --resource-group "${RESOURCE_GROUP}" \
    --template-file infrastructure/main.bicep \
    --parameters \
        location="${AZURE_LOCATION}" \
        openAiLocation="${OPENAI_LOCATION}" \
        vmSku="${VM_SKU}" \
        vmssMinInstances="${VMSS_MIN_INSTANCES}" \
        vmssMaxInstances="${VMSS_MAX_INSTANCES}" \
        chatModelName="${CHAT_MODEL_NAME}" \
        chatModelVersion="${CHAT_MODEL_VERSION}" \
        chatModelSku="${CHAT_MODEL_SKU}" \
        chatModelCapacityTpm="${CHAT_CAPACITY_TPM}" \
        embeddingModelVersion="${EMBEDDING_MODEL_VERSION}" \
        embeddingModelSku="${EMBEDDING_MODEL_SKU}" \
        embeddingModelCapacityTpm="${EMBEDDING_CAPACITY_TPM}" \
        deployManagedRedis="${redis_flag}" \
        deployAzureOpenAi="${DEPLOY_AZURE_OPENAI}" \
        existingOpenAiEndpoint="${EXISTING_OPENAI_ENDPOINT}" \
        enableNatGateway="${ENABLE_NAT_GATEWAY}" \
        sshPublicKey="${SSH_PUB_KEY}" \
        adminAllowedCidr="${MY_IP}" \
        repoGitUrl="${REPO_GIT_URL}" \
        alertEmail="${ALERT_EMAIL}" \
        "${extra_params[@]}" \
    --output table
}

echo "[2/6] Deploying Azure Bicep stack (infrastructure/main.bicep)..."
echo "      (Please keep this tab open: Azure Managed Redis Balanced_B0 + VMSS takes ~10-18 minutes.)"
set +e
run_bicep_deploy "${DEPLOY_MANAGED_REDIS}" 2> >(tee /tmp/semcache_bicep_err.log >&2)
DEPLOY_RC=$?
set -e

if [[ "${DEPLOY_RC}" -ne 0 ]]; then
  if [[ "${DEPLOY_MANAGED_REDIS}" == "true" ]] && grep -qiE "redisEnterprise|managedRedis|Microsoft\.Cache" /tmp/semcache_bicep_err.log && ! grep -qiE "CognitiveServices|ServiceModel" /tmp/semcache_bicep_err.log; then
    echo "[WARN] Azure for Students blocked or timed out Managed Redis in '${AZURE_LOCATION}'."
    echo "[WARN] Automatically redeploying with DEPLOY_MANAGED_REDIS=false (in-memory LFU+TTL vector semantic cache)..."
    DEPLOY_MANAGED_REDIS="false"
    run_bicep_deploy "false"
  else
    echo "[ERROR] Bicep deployment failed. Copy the error message above and paste it into chat."
    exit "${DEPLOY_RC}"
  fi
fi

DEPLOY_OUT="$(az deployment group show \
  --resource-group "${RESOURCE_GROUP}" \
  --name "semcache-deploy" \
  --query 'properties.outputs' \
  --output json)"

LB_URL="$(echo "${DEPLOY_OUT}" | jq -r '.serviceEndpointUrl.value')"
BLOB_URL="$(echo "${DEPLOY_OUT}" | jq -r '.storageBlobEndpoint.value')"
STORAGE_NAME="$(echo "${DEPLOY_OUT}" | jq -r '.storageAccountName.value')"
VMSS_NAME="$(echo "${DEPLOY_OUT}" | jq -r '.vmssName.value')"
AOAI_URL="$(echo "${DEPLOY_OUT}" | jq -r '.openAiEndpoint.value')"

echo "[3/6] Granting signed-in team member RBAC access to Blob Storage & Azure OpenAI..."
SIGNED_IN_USER_OID="$(az ad signed-in-user show --query id -o tsv 2>/dev/null || true)"
STORAGE_ID="$(az storage account show -g "${RESOURCE_GROUP}" -n "${STORAGE_NAME}" --query id -o tsv)"
if [[ -n "${SIGNED_IN_USER_OID}" ]]; then
  az role assignment create \
    --assignee-object-id "${SIGNED_IN_USER_OID}" \
    --assignee-principal-type User \
    --role "Storage Blob Data Contributor" \
    --scope "${STORAGE_ID}" >/dev/null 2>&1 || true

  if [[ "${DEPLOY_AZURE_OPENAI}" == "true" ]]; then
    AOAI_ID="$(az cognitiveservices account list -g "${RESOURCE_GROUP}" --query "[?kind=='OpenAI']|[0].id" -o tsv)"
    if [[ -n "${AOAI_ID}" ]]; then
      az role assignment create \
        --assignee-object-id "${SIGNED_IN_USER_OID}" \
        --assignee-principal-type User \
        --role "Cognitive Services OpenAI User" \
        --scope "${AOAI_ID}" >/dev/null 2>&1 || true
    fi
  fi
fi

echo "[4/6] Packaging & uploading private application bundle + datasets directly to Azure Blob Storage..."
# Use the committed datasets (QQP sample) when present; build them only on a fresh checkout.
if [[ ! -f data/processed/test_queries.json || ! -f data/processed/validation_queries.json ]]; then
  python3 -m experiments.build_datasets
fi
BUNDLE_TMP="/tmp/semcache-app-bundle.tar.gz"
tar -czf "${BUNDLE_TMP}" backend experiments data scripts requirements.txt Dockerfile README.md

# Wait briefly for RBAC propagation before uploading with Entra ID login
for attempt in 1 2 3 4 5 6; do
  if az storage blob upload \
    --account-name "${STORAGE_NAME}" \
    --container-name "raw" \
    --name "app-bundle.tar.gz" \
    --file "${BUNDLE_TMP}" \
    --auth-mode login \
    --overwrite >/dev/null 2>&1; then
    break
  fi
  echo "  Waiting 10s for Storage RBAC propagation (attempt ${attempt}/6)..."
  sleep 10
done
rm -f "${BUNDLE_TMP}"

for RAW_FILE in data/raw/*.json data/raw/*.parquet; do
  [[ -f "${RAW_FILE}" ]] || continue
  az storage blob upload --account-name "${STORAGE_NAME}" --container-name "raw" --name "$(basename "${RAW_FILE}")" --file "${RAW_FILE}" --auth-mode login --overwrite >/dev/null
done
az storage blob upload --account-name "${STORAGE_NAME}" --container-name "processed" --name "validation_queries.json" --file "data/processed/validation_queries.json" --auth-mode login --overwrite >/dev/null
az storage blob upload --account-name "${STORAGE_NAME}" --container-name "processed" --name "test_queries.json" --file "data/processed/test_queries.json" --auth-mode login --overwrite >/dev/null

echo "[5/6] Triggering Managed-Identity code bootstrap across active VMSS instances (${VMSS_NAME})..."
INSTANCES="$(az vmss list-instances -g "${RESOURCE_GROUP}" -n "${VMSS_NAME}" --query "[].instanceId" -o tsv)"
for INST_ID in ${INSTANCES}; do
  echo "  -> Bootstrapping VMSS instance ${INST_ID}..."
  az vmss run-command invoke \
    --resource-group "${RESOURCE_GROUP}" \
    --name "${VMSS_NAME}" \
    --instance-id "${INST_ID}" \
    --command-id RunShellScript \
    --scripts "/usr/local/bin/bootstrap-semcache.sh" >/dev/null
done

echo "[6/6] Probing Azure Load Balancer health endpoint (${LB_URL}/health)..."
for probe in 1 2 3 4 5 6 7 8; do
  if curl -fsSL "${LB_URL}/health" -o /tmp/semcache_health.json 2>/dev/null; then
    cat /tmp/semcache_health.json | jq .
    rm -f /tmp/semcache_health.json
    break
  fi
  echo "  Waiting 10s for Load Balancer health probe to mark instances healthy (${probe}/8)..."
  sleep 10
done

echo ""
echo "=================================================================="
echo "Azure Deployment Succeeded!"
echo "  Resource Group   : ${RESOURCE_GROUP}"
echo "  Load Balancer URL: ${LB_URL}"
echo "  Health Check     : ${LB_URL}/health"
echo "  Swagger Docs     : ${LB_URL}/docs"
echo "  Azure OpenAI URL : ${AOAI_URL}"
echo "  Blob Storage URL : ${BLOB_URL}"
echo "=================================================================="
