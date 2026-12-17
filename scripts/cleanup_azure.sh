#!/usr/bin/env bash
# ==============================================================================
# Cost-Control Script for Azure Compute Deallocation & Resource Group Teardown
# Modes:
#   ./scripts/cleanup_azure.sh stop     # Deallocates VMSS instances overnight (Rubric B2)
#   ./scripts/cleanup_azure.sh start    # Starts VMSS instances before live demo
#   ./scripts/cleanup_azure.sh destroy  # Deletes entire Resource Group after grading ($0 cost)
# ==============================================================================
set -euo pipefail

MODE="${1:-stop}"
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-cs489-semcache}"

case "${MODE}" in
  stop)
    VMSS_NAME="$(az vmss list -g "${RESOURCE_GROUP}" --query '[0].name' -o tsv)"
    echo "[COST GUARD] Deallocating VMSS '${VMSS_NAME}' in '${RESOURCE_GROUP}' so VM compute billing stops..."
    az vmss deallocate --resource-group "${RESOURCE_GROUP}" --name "${VMSS_NAME}"
    echo "[NOTE] Remember NAT Gateway and Standard Load Balancer still bill hourly until 'destroy' is run."
    ;;
  start)
    VMSS_NAME="$(az vmss list -g "${RESOURCE_GROUP}" --query '[0].name' -o tsv)"
    echo "[INFO] Starting VMSS '${VMSS_NAME}' in '${RESOURCE_GROUP}'..."
    az vmss start --resource-group "${RESOURCE_GROUP}" --name "${VMSS_NAME}"
    ;;
  destroy)
    echo "[DESTROY] Deleting entire Resource Group '${RESOURCE_GROUP}' to stop ALL Azure charges..."
    az group delete --name "${RESOURCE_GROUP}" --yes --no-wait
    echo "[OK] Deletion initiated in background. Verify in Azure Portal that '${RESOURCE_GROUP}' disappears."
    ;;
  *)
    echo "Usage: $0 {stop|start|destroy}"
    exit 1
    ;;
esac
