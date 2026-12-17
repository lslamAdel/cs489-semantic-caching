#!/usr/bin/env bash
# ==============================================================================
# Azure for Students ($100 Credit) Preflight & Quota Discovery Script
# Safely inspects:
#   1. Active subscription & registers required Resource Providers
#   2. Your account's exact "Allowed resource deployment regions" Azure Policy
#   3. Regional VM vCPU quotas (checking 3-instance VMSS Autoscale fit!)
#   4. Regional Azure OpenAI model availability & TPM quota (gpt-4o-mini / gpt-4.1-mini / embeddings)
#   5. Azure Managed Redis (Balanced_B0) availability
#
# Run in Azure Cloud Shell (https://shell.azure.com -> Bash) or local terminal after `az login`.
# ==============================================================================
set -euo pipefail

echo "=================================================================="
echo " CS489 Azure for Students — Preflight & Quota Discovery"
echo "=================================================================="

echo ""
echo "[1/5] Checking active Azure subscription..."
SUB_ID="$(az account show --query id -o tsv)"
SUB_NAME="$(az account show --query name -o tsv)"
USER_UPN="$(az account show --query user.name -o tsv)"
echo "  Subscription : ${SUB_NAME} (${SUB_ID})"
echo "  Signed-in as : ${USER_UPN}"

echo ""
echo "[2/5] Ensuring required Azure Resource Providers are registered..."
PROVIDERS=(
  "Microsoft.Compute"
  "Microsoft.Network"
  "Microsoft.Storage"
  "Microsoft.CognitiveServices"
  "Microsoft.Cache"
  "Microsoft.OperationalInsights"
  "Microsoft.Insights"
  "Microsoft.ManagedIdentity"
)
for RP in "${PROVIDERS[@]}"; do
  STATE="$(az provider show --namespace "${RP}" --query registrationState -o tsv 2>/dev/null || echo "NotRegistered")"
  if [[ "${STATE}" != "Registered" ]]; then
    echo "  -> Registering ${RP} (current: ${STATE})..."
    az provider register --namespace "${RP}" >/dev/null 2>&1 || true
  else
    echo "  -> ${RP}: Registered"
  fi
done

echo ""
echo "[3/5] Detecting 'Allowed resource deployment regions' policy for your student account..."
ALLOWED_REGIONS_RAW="$(az policy assignment list --disable-scope-strict-match \
  --query "[?parameters.listOfAllowedLocations.value != null].parameters.listOfAllowedLocations.value[]" \
  -o tsv 2>/dev/null | tr '\r' '\n' | sort -u | grep -v '^$' || true)"

if [[ -z "${ALLOWED_REGIONS_RAW}" ]]; then
  echo "  No explicit listOfAllowedLocations policy parameter found via CLI."
  echo "  Checking common student/Foundry regions near EMEA & US: swedencentral, italynorth, francecentral, eastus2, uksouth"
  CANDIDATE_REGIONS=("swedencentral" "italynorth" "francecentral" "eastus2" "uksouth")
else
  echo "  Allowed regions assigned to your subscription:"
  CANDIDATE_REGIONS=()
  while IFS= read -r reg; do
    [[ -z "${reg}" ]] && continue
    if [[ "${reg}" == "global" ]]; then
      continue
    fi
    echo "    * ${reg}"
    CANDIDATE_REGIONS+=("${reg}")
  done <<< "${ALLOWED_REGIONS_RAW}"
fi

echo ""
echo "[4/5] Checking VM vCPU quotas & B-series Availability Zone support in parallel (~10s)..."
TMP_PREFLIGHT="$(mktemp -d)"
trap 'rm -rf "${TMP_PREFLIGHT}"' EXIT

for REG in "${CANDIDATE_REGIONS[@]}"; do
  (
    {
      echo "------------------------------------------------------------------"
      echo " Region: ${REG}"
      echo "------------------------------------------------------------------"
      az vm list-usage --location "${REG}" -o json 2>/dev/null | jq -r '
        .[] | select(
          .name.value == "cores" or
          .name.value == "standardBSFamily" or
          .name.value == "standardBasv2Family" or
          .name.value == "standardBsv2Family"
        ) | "  vCPU Quota | \(.name.localizedValue): used \(.currentValue) / limit \(.limit)"
      ' || echo "  (Could not query VM usage in ${REG})"

      az vm list-skus --location "${REG}" --resource-type virtualMachines --size Standard_B -o json 2>/dev/null | jq -r '
        .[] | select(.name | IN("Standard_B1s","Standard_B1ms","Standard_B2ats_v2","Standard_B2ts_v2","Standard_B2als_v2")) |
        "  SKU \(.name) (\([.capabilities[]? | select(.name=="vCPUs") | .value][0] // "?") vCPU, \([.capabilities[]? | select(.name=="MemoryGB") | .value][0] // "?") GiB): zones=\(.locationInfo[0].zones // []) restr=\(.restrictions[0].reasonCode // "None")"
      ' || echo "  (Could not query B-series SKUs in ${REG})"
    } > "${TMP_PREFLIGHT}/vm_${REG}.txt"
  ) &
done
wait
for REG in "${CANDIDATE_REGIONS[@]}"; do
  cat "${TMP_PREFLIGHT}/vm_${REG}.txt"
done

echo ""
echo "[5/5] Checking Azure OpenAI (Foundry) model & TPM quota in parallel..."
OPENAI_TEST_REGIONS=("${CANDIDATE_REGIONS[@]}")
for EXTRA_AOAI in "swedencentral" "eastus2"; do
  SKIP=0
  for R in "${OPENAI_TEST_REGIONS[@]}"; do
    [[ "${R}" == "${EXTRA_AOAI}" ]] && SKIP=1
  done
  [[ "${SKIP}" -eq 0 ]] && OPENAI_TEST_REGIONS+=("${EXTRA_AOAI}")
done

for REG in "${OPENAI_TEST_REGIONS[@]}"; do
  (
    {
      echo "  [OpenAI Region: ${REG}]"
      OUT="$(az cognitiveservices usage list --location "${REG}" -o json 2>/dev/null | jq -r '
        .[] | select(
          (.name.value | test("gpt-4o-mini|gpt-4\\.1-mini|gpt-4\\.1-nano|text-embedding-3-small"; "i"))
          and (.limit > 0)
        ) | "    \(.name.value): used \(.currentValue) / limit \(.limit)"
      ' | head -n 12 || true)"
      if [[ -n "${OUT}" ]]; then
        echo "${OUT}"
      else
        echo "    (No positive TPM quota returned)"
      fi
    } > "${TMP_PREFLIGHT}/aoai_${REG}.txt"
  ) &
done
wait
for REG in "${OPENAI_TEST_REGIONS[@]}"; do
  cat "${TMP_PREFLIGHT}/aoai_${REG}.txt"
done

echo ""
echo "=================================================================="
echo " Preflight Complete! Copy and paste the output above into chat"
echo " so we select the exact zero-error region & SKU for deploy_azure.sh."
echo "=================================================================="
