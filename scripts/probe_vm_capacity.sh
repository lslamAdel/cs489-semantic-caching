#!/usr/bin/env bash
# ==============================================================================
# Probe which VM sizes / Availability Zones currently have allocatable capacity.
# Creates one tiny throwaway VM at a time (no public IP) in the existing private
# app subnet, records success / failure, and deletes it immediately.
# Each probe costs a fraction of a cent. Stops once one size works in 2 zones.
#
# Usage:  ./scripts/probe_vm_capacity.sh
#         SIZES="Standard_B2s Standard_D2as_v5" ZONES="1 2 3" ./scripts/probe_vm_capacity.sh
# ==============================================================================
set -uo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-rg-cs489-semcache}"
LOCATION="${AZURE_LOCATION:-swedencentral}"
SIZES="${SIZES:-Standard_B2als_v2 Standard_B2as_v2 Standard_B2s Standard_D2als_v6 Standard_D2as_v5 Standard_D2als_v5}"
ZONES="${ZONES:-1 2 3}"
SSH_KEY_PATH="${SSH_KEY_PATH:-$HOME/.ssh/id_ed25519.pub}"
IMAGE="Canonical:ubuntu-24_04-lts:server:latest"

VNET_NAME="$(az network vnet list -g "${RESOURCE_GROUP}" --query "[0].name" -o tsv)"
if [[ -z "${VNET_NAME}" ]]; then
  echo "[ERROR] No VNet found in ${RESOURCE_GROUP}. Run deploy_azure.sh once first." >&2
  exit 1
fi
SUBNET_ID="$(az network vnet subnet show -g "${RESOURCE_GROUP}" --vnet-name "${VNET_NAME}" -n snet-private-app --query id -o tsv)"
[[ -f "${SSH_KEY_PATH}" ]] || ssh-keygen -t ed25519 -f "${SSH_KEY_PATH%.pub}" -N "" -q

echo "Probing in ${LOCATION} via ${VNET_NAME}/snet-private-app"
printf "%-20s %-5s %s\n" "SIZE" "ZONE" "RESULT"
RECOMMEND=""

for SIZE in ${SIZES}; do
  OK_ZONES=()
  for Z in ${ZONES}; do
    NAME="probe-$(echo "${SIZE}" | tr 'A-Z_' 'a-z-' | sed 's/standard-//')-z${Z}"
    OUT="$(az vm create -g "${RESOURCE_GROUP}" -n "${NAME}" -l "${LOCATION}" \
            --image "${IMAGE}" --size "${SIZE}" --zone "${Z}" \
            --subnet "${SUBNET_ID}" --public-ip-address "" --nsg "" \
            --admin-username azureuser --ssh-key-values "${SSH_KEY_PATH}" \
            --os-disk-delete-option Delete --nic-delete-option Delete \
            --storage-sku Standard_LRS --only-show-errors -o none 2>&1)"
    if [[ $? -eq 0 ]]; then
      RESULT="OK"
      OK_ZONES+=("${Z}")
    else
      CODE="$(echo "${OUT}" | grep -oE 'ZonalAllocationFailed|AllocationFailed|SkuNotAvailable|QuotaExceeded|OperationNotAllowed|InvalidParameter|[A-Za-z]+Failed' | head -1)"
      RESULT="FAIL (${CODE:-$(echo "${OUT}" | head -c 120)})"
    fi
    printf "%-20s %-5s %s\n" "${SIZE}" "${Z}" "${RESULT}"
    # Always clean up (VM may exist in a Failed state even when creation failed)
    az vm delete -g "${RESOURCE_GROUP}" -n "${NAME}" --yes --only-show-errors -o none 2>/dev/null || true
    az network nic delete -g "${RESOURCE_GROUP}" -n "${NAME}VMNic" --only-show-errors -o none 2>/dev/null || true
  done
  if [[ ${#OK_ZONES[@]} -ge 2 ]]; then
    ZJSON="[$(printf '"%s",' "${OK_ZONES[@]:0:2}" | sed 's/,$//')]"
    RECOMMEND="VM_SKU=${SIZE} VMSS_ZONES='${ZJSON}'"
    break
  elif [[ ${#OK_ZONES[@]} -eq 1 && -z "${RECOMMEND}" ]]; then
    RECOMMEND="VM_SKU=${SIZE} VMSS_ZONES='[\"${OK_ZONES[0]}\"]'   # single zone only"
  fi
done

echo
if [[ -n "${RECOMMEND}" ]]; then
  echo "Recommended overrides for deploy_azure.sh:  ${RECOMMEND}"
else
  echo "No zonal capacity found. Try a regional (non-zonal) scale set:  VMSS_ZONES='[]'"
fi
