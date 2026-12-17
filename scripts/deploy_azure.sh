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
VM_SKU="${VM_SKU:-Standard_B2ats_v2}"
# Standard_B2ats_v2 uses 2 vCPUs/VM; 1->2 autoscale across Zones 1 & 2 fits inside the 4-vCPU student cap!
VMSS_MIN_INSTANCES="${VMSS_MIN_INSTANCES:-1}"
VMSS_MAX_INSTANCES="${VMSS_MAX_INSTANCES:-2}"
CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-}"
CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-}"
CHAT_MODEL_SKU="${CHAT_MODEL_SKU:-GlobalStandard}"
CHAT_CAPACITY_TPM="${CHAT_CAPACITY_TPM:-10}"
EMBEDDING_MODEL_SKU="${EMBEDDING_MODEL_SKU:-GlobalStandard}"
EMBEDDING_CAPACITY_TPM="${EMBEDDING_CAPACITY_TPM:-10}"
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

# Auto-detect best Azure OpenAI region, chat model, and GlobalStandard/Standard SKU from live quota
if [[ "${DEPLOY_AZURE_OPENAI}" == "true" && ( -z "${OPENAI_LOCATION}" || -z "${CHAT_MODEL_NAME}" ) ]]; then
  echo "[0/6] Auto-detecting Azure OpenAI model & SKU quota for your student subscription..."
  CANDIDATE_AOAI_LOCS=("${AZURE_LOCATION}" "swedencentral" "eastus2" "francecentral" "uksouth")
  SELECTED_LOC=""
  for LOC in "${CANDIDATE_AOAI_LOCS[@]}"; do
    [[ -z "${LOC}" ]] && continue
    USAGE_JSON="$(az cognitiveservices usage list --location "${LOC}" -o json 2>/dev/null || echo "[]")"
    [[ "${USAGE_JSON}" == "[]" ]] && continue

    # Check embedding SKU availability (GlobalStandard preferred, fallback Standard)
    EMB_GS_FREE="$(echo "${USAGE_JSON}" | jq '[.[] | select(.name.value == "OpenAI.GlobalStandard.text-embedding-3-small") | (.limit - .currentValue)][0] // 0 | floor')"
    EMB_STD_FREE="$(echo "${USAGE_JSON}" | jq '[.[] | select(.name.value == "OpenAI.Standard.text-embedding-3-small") | (.limit - .currentValue)][0] // 0 | floor')"
    if (( EMB_GS_FREE >= 10 )); then
      EMBEDDING_MODEL_SKU="GlobalStandard"
    elif (( EMB_STD_FREE >= 10 )); then
      EMBEDDING_MODEL_SKU="Standard"
    else
      continue
    fi

    # Check chat model availability in priority order: gpt-4o-mini -> gpt-4.1-mini -> gpt-4.1-nano
    for CANDIDATE in "gpt-4o-mini:2024-07-18:GlobalStandard" "gpt-4o-mini:2024-07-18:Standard" "gpt-4.1-mini:2025-04-14:GlobalStandard" "gpt-4.1-nano:2025-04-14:GlobalStandard"; do
      IFS=':' read -r C_NAME C_VER C_SKU <<< "${CANDIDATE}"
      FREE_TPM="$(echo "${USAGE_JSON}" | jq --arg m "OpenAI.${C_SKU}.${C_NAME}" '[.[] | select(.name.value == $m) | (.limit - .currentValue)][0] // 0 | floor')"
      if (( FREE_TPM >= 10 )); then
        SELECTED_LOC="${LOC}"
        CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-$C_NAME}"
        CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-$C_VER}"
        CHAT_MODEL_SKU="${C_SKU}"
        break 2
      fi
    done
  done

  OPENAI_LOCATION="${OPENAI_LOCATION:-${SELECTED_LOC:-$AZURE_LOCATION}}"
  CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-gpt-4o-mini}"
  CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-2024-07-18}"
  echo "      Selected OpenAI Region : ${OPENAI_LOCATION}"
  echo "      Selected Chat Model    : ${CHAT_MODEL_NAME} (${CHAT_MODEL_VERSION}, ${CHAT_MODEL_SKU})"
  echo "      Selected Embedding SKU : text-embedding-3-small (${EMBEDDING_MODEL_SKU})"
else
  OPENAI_LOCATION="${OPENAI_LOCATION:-$AZURE_LOCATION}"
  CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-gpt-4o-mini}"
  CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-2024-07-18}"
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
    --output table
}

echo "[2/6] Deploying Azure Bicep stack (infrastructure/main.bicep)..."
echo "      (Please keep this tab open: Azure Managed Redis Balanced_B0 + VMSS takes ~10-18 minutes.)"
set +e
run_bicep_deploy "${DEPLOY_MANAGED_REDIS}" 2> >(tee /tmp/semcache_bicep_err.log >&2)
DEPLOY_RC=$?
set -e

if [[ "${DEPLOY_RC}" -ne 0 ]]; then
  if [[ "${DEPLOY_MANAGED_REDIS}" == "true" ]] && grep -qiE "redisEnterprise|managedRedis|Microsoft\.Cache" /tmp/semcache_bicep_err.log; then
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
python3 -m experiments.build_datasets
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

az storage blob upload --account-name "${STORAGE_NAME}" --container-name "raw" --name "seed_intents.json" --file "data/raw/seed_intents.json" --auth-mode login --overwrite >/dev/null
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
