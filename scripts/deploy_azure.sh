#!/usr/bin/env bash
# ==============================================================================
# Reproducible Azure Infrastructure, Code Bundle & Dataset Deployment Script
# Tailored for Azure for Students ($100 Credit) & Private Team Repositories
#
# Usage:
#   export AZURE_LOCATION="swedencentral"   # Chosen from preflight_azure_student.sh
#   export VM_SKU="Standard_B1ms"           # 1 vCPU/VM -> 2..3 autoscale fits 4-vCPU quota!
#   export ALERT_EMAIL="your.email@university.edu"
#   ./scripts/deploy_azure.sh
# ==============================================================================
set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-rg-cs489-semcache}"
AZURE_LOCATION="${AZURE_LOCATION:-swedencentral}"
OPENAI_LOCATION="${OPENAI_LOCATION:-$AZURE_LOCATION}"
VM_SKU="${VM_SKU:-Standard_B2ats_v2}"
VMSS_MIN_INSTANCES="${VMSS_MIN_INSTANCES:-2}"
VMSS_MAX_INSTANCES="${VMSS_MAX_INSTANCES:-3}"
CHAT_MODEL_NAME="${CHAT_MODEL_NAME:-gpt-4o-mini}"
CHAT_MODEL_VERSION="${CHAT_MODEL_VERSION:-2024-07-18}"
CHAT_CAPACITY_TPM="${CHAT_CAPACITY_TPM:-10}"
EMBEDDING_CAPACITY_TPM="${EMBEDDING_CAPACITY_TPM:-10}"
DEPLOY_MANAGED_REDIS="${DEPLOY_MANAGED_REDIS:-true}"
DEPLOY_AZURE_OPENAI="${DEPLOY_AZURE_OPENAI:-true}"
EXISTING_OPENAI_ENDPOINT="${EXISTING_OPENAI_ENDPOINT:-}"
ENABLE_NAT_GATEWAY="${ENABLE_NAT_GATEWAY:-true}"
REPO_GIT_URL="${REPO_GIT_URL:-}"
ALERT_EMAIL="${ALERT_EMAIL:-student@university.edu}"
SSH_KEY_PATH="${SSH_KEY_PATH:-$HOME/.ssh/id_ed25519.pub}"

if [[ ! -f "${SSH_KEY_PATH}" ]]; then
  echo "[INFO] Generating dedicated SSH ED25519 key pair at ${SSH_KEY_PATH%.pub}..."
  mkdir -p "$(dirname "${SSH_KEY_PATH}")"
  ssh-keygen -t ed25519 -f "${SSH_KEY_PATH%.pub}" -N "" -C "cs489-semcache"
fi
SSH_PUB_KEY="$(cat "${SSH_KEY_PATH}")"

# Detect caller's current IPv4/32 for least-privilege NSG rule (no 0.0.0.0/0 SSH!)
MY_IP="$(curl -fsSL https://api.ipify.org)/32"
echo "[INFO] Restricting admin subnet SSH NSG rule strictly to ${MY_IP}"

echo "[1/6] Creating Resource Group '${RESOURCE_GROUP}' in '${AZURE_LOCATION}'..."
az group create --name "${RESOURCE_GROUP}" --location "${AZURE_LOCATION}" --output table

echo "[2/6] Deploying Azure Bicep stack (infrastructure/main.bicep)..."
echo "      (Note: If DEPLOY_MANAGED_REDIS=true, Balanced_B0 creation takes ~15-20 minutes.)"
DEPLOY_OUT="$(az deployment group create \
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
      chatModelCapacityTpm="${CHAT_CAPACITY_TPM}" \
      embeddingModelCapacityTpm="${EMBEDDING_CAPACITY_TPM}" \
      deployManagedRedis="${DEPLOY_MANAGED_REDIS}" \
      deployAzureOpenAi="${DEPLOY_AZURE_OPENAI}" \
      existingOpenAiEndpoint="${EXISTING_OPENAI_ENDPOINT}" \
      enableNatGateway="${ENABLE_NAT_GATEWAY}" \
      sshPublicKey="${SSH_PUB_KEY}" \
      adminAllowedCidr="${MY_IP}" \
      repoGitUrl="${REPO_GIT_URL}" \
      alertEmail="${ALERT_EMAIL}" \
  --query 'properties.outputs' \
  --output json)"

LB_URL="$(echo "${DEPLOY_OUT}" | jq -r '.serviceEndpointUrl.value')"
BLOB_URL="$(echo "${DEPLOY_OUT}" | jq -r '.storageBlobEndpoint.value')"
STORAGE_NAME="$(echo "${DEPLOY_OUT}" | jq -r '.storageAccountName.value')"
VMSS_NAME="$(echo "${DEPLOY_OUT}" | jq -r '.vmssName.value')"
AOAI_URL="$(echo "${DEPLOY_OUT}" | jq -r '.openAiEndpoint.value')"

echo "[3/6] Granting signed-in team member RBAC access to Blob Storage & Azure OpenAI..."
SIGNED_IN_USER_OID="$(az ad signed-in-user show --query id -o tsv)"
STORAGE_ID="$(az storage account show -g "${RESOURCE_GROUP}" -n "${STORAGE_NAME}" --query id -o tsv)"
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

echo "[4/6] Packaging & uploading private application bundle + datasets directly to Azure Blob Storage..."
python3 -m experiments.build_datasets
BUNDLE_TMP="/tmp/semcache-app-bundle.tar.gz"
tar -czf "${BUNDLE_TMP}" backend experiments data scripts requirements.txt Dockerfile README.md

# Wait briefly for RBAC propagation before uploading with Entra ID login
for attempt in 1 2 3 4 5; do
  if az storage blob upload \
    --account-name "${STORAGE_NAME}" \
    --container-name "raw" \
    --name "app-bundle.tar.gz" \
    --file "${BUNDLE_TMP}" \
    --auth-mode login \
    --overwrite >/dev/null 2>&1; then
    break
  fi
  echo "  Waiting 10s for Storage RBAC propagation (attempt ${attempt}/5)..."
  sleep 10
done
rm -f "${BUNDLE_TMP}"

az storage blob upload --account-name "${STORAGE_NAME}" --container-name "raw" --name "seed_intents.json" --file "data/raw/seed_intents.json" --auth-mode login --overwrite >/dev/null
az storage blob upload --account-name "${STORAGE_NAME}" --container-name "processed" --name "validation_queries.json" --file "data/processed/validation_queries.json" --auth-mode login --overwrite >/dev/null
az storage blob upload --account-name "${STORAGE_NAME}" --container-name "processed" --name "test_queries.json" --file "data/processed/test_queries.json" --auth-mode login --overwrite >/dev/null

echo "[5/6] Triggering Managed-Identity code bootstrap across all active VMSS instances (${VMSS_NAME})..."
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
for probe in 1 2 3 4 5 6; do
  if curl -fsSL "${LB_URL}/health" -o /tmp/semcache_health.json 2>/dev/null; then
    cat /tmp/semcache_health.json | jq .
    rm -f /tmp/semcache_health.json
    break
  fi
  echo "  Waiting 10s for Load Balancer health probe to mark instances healthy (${probe}/6)..."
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
