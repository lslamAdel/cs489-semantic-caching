#!/usr/bin/env bash
# ==============================================================================
# Live VMSS Autoscale demonstration (Rubric B6) - run from the repo root in Azure Cloud Shell.
#
#   export LB_URL="http://<LOAD_BALANCER_IP>"
#   ./scripts/autoscale_demo.sh traffic   # real semantic-cache traffic, temporarily lowered CPU thresholds
#   ./scripts/autoscale_demo.sh stress    # synthetic CPU burn on the first instance, production thresholds (60/25)
#   ./scripts/autoscale_demo.sh restore   # put production thresholds (60% out / 25% in) back
#   ./scripts/autoscale_demo.sh status    # show instances, zones, CPU and autoscale history
#
# Why "traffic" lowers the thresholds: the service is I/O-bound (each request mostly waits on the
# Azure OpenAI embedding call), so a 2-vCPU VM rarely reaches 60% CPU. Lowering the thresholds for
# the demo, and restoring them afterwards, is stated openly in the report.
# ==============================================================================
set -euo pipefail

MODE="${1:-status}"
RESOURCE_GROUP="${RESOURCE_GROUP:-rg-cs489-semcache}"
DURATION="${DURATION:-900}"                 # seconds of load: CPU metric lags 1-3 min, ramp ~5 min, rule needs a 3-min average, VM boot ~3 min
CONCURRENCY="${CONCURRENCY:-32}"
DEMO_SCALE_OUT_CPU="${DEMO_SCALE_OUT_CPU:-20}"
DEMO_SCALE_IN_CPU="${DEMO_SCALE_IN_CPU:-8}"
PROD_SCALE_OUT_CPU=60
PROD_SCALE_IN_CPU=25
EMBEDDING_DEMO_TPM="${EMBEDDING_DEMO_TPM:-150}"   # pay-per-token: higher rate limit costs nothing extra

VMSS_NAME="$(az vmss list -g "${RESOURCE_GROUP}" --query "[0].name" -o tsv)"
VMSS_ID="$(az vmss show -g "${RESOURCE_GROUP}" -n "${VMSS_NAME}" --query id -o tsv)"
AUTOSCALE_NAME="$(az monitor autoscale list -g "${RESOURCE_GROUP}" --query "[0].name" -o tsv)"
PROFILE_NAME="$(az monitor autoscale show -g "${RESOURCE_GROUP}" -n "${AUTOSCALE_NAME}" --query "profiles[0].name" -o tsv)"

set_rules() {
  local out="$1" in="$2"
  echo "[autoscale] Setting rules on '${AUTOSCALE_NAME}': scale OUT if CPU > ${out}% (avg 3m), scale IN if CPU < ${in}% (avg 5m)"
  az monitor autoscale rule delete -g "${RESOURCE_GROUP}" --autoscale-name "${AUTOSCALE_NAME}" \
    --profile-name "${PROFILE_NAME}" --index '*' -o none
  az monitor autoscale rule create -g "${RESOURCE_GROUP}" --autoscale-name "${AUTOSCALE_NAME}" \
    --profile-name "${PROFILE_NAME}" --condition "Percentage CPU > ${out} avg 3m" --scale out 1 --cooldown 3 -o none
  az monitor autoscale rule create -g "${RESOURCE_GROUP}" --autoscale-name "${AUTOSCALE_NAME}" \
    --profile-name "${PROFILE_NAME}" --condition "Percentage CPU < ${in} avg 5m" --scale in 1 --cooldown 5 -o none
  az monitor autoscale rule list -g "${RESOURCE_GROUP}" --autoscale-name "${AUTOSCALE_NAME}" \
    --profile-name "${PROFILE_NAME}" -o table
}

raise_embedding_rate_limit() {
  local aoai
  aoai="$(az cognitiveservices account list -g "${RESOURCE_GROUP}" --query "[0].name" -o tsv)"
  echo "[openai] Raising text-embedding-3-small rate limit to ${EMBEDDING_DEMO_TPM}K TPM on '${aoai}' (no extra cost)"
  az cognitiveservices account deployment create -g "${RESOURCE_GROUP}" -n "${aoai}" \
    --deployment-name text-embedding-3-small --model-name text-embedding-3-small --model-version 1 \
    --model-format OpenAI --sku-name GlobalStandard --sku-capacity "${EMBEDDING_DEMO_TPM}" -o none
}

status_line() {
  local count zones cpu
  count="$(az vmss list-instances -g "${RESOURCE_GROUP}" -n "${VMSS_NAME}" --query "length(@)" -o tsv 2>/dev/null || echo '?')"
  zones="$(az vmss list-instances -g "${RESOURCE_GROUP}" -n "${VMSS_NAME}" --query "[].zones[0]" -o tsv 2>/dev/null | paste -sd, - || echo '?')"
  cpu="$(az monitor metrics list --resource "${VMSS_ID}" --metric "Percentage CPU" --interval PT1M \
          --aggregation Average --offset 10m \
          --query "value[0].timeseries[0].data[?average!=null] | [-1].average" -o tsv 2>/dev/null || echo '?')"
  printf '[%s] instances=%s zones=[%s] avg_cpu_last_min=%s%%\n' "$(date -u +%H:%M:%S)" "${count}" "${zones}" "${cpu:-?}"
}

show_history() {
  echo "[autoscale] Recent autoscale events (also in Portal: VMSS -> Scaling -> Run history):"
  az monitor activity-log list -g "${RESOURCE_GROUP}" --offset 2h \
    --query "[?contains(operationName.value, 'AutoscaleSettings/Scale')].{time:eventTimestamp, op:operationName.localizedValue, status:status.localizedValue}" \
    -o table 2>/dev/null || true
  az monitor autoscale show -g "${RESOURCE_GROUP}" -n "${AUTOSCALE_NAME}" \
    --query "profiles[0].capacity" -o table
}

monitor_while() {
  local pid="$1"
  while kill -0 "${pid}" 2>/dev/null; do
    status_line
    sleep 30
  done
}

case "${MODE}" in
  traffic)
    : "${LB_URL:?Set LB_URL first, e.g. export LB_URL=http://<LOAD_BALANCER_IP>}"
    raise_embedding_rate_limit
    set_rules "${DEMO_SCALE_OUT_CPU}" "${DEMO_SCALE_IN_CPU}"
    status_line
    echo "[load] ${CONCURRENCY} workers for ${DURATION}s -> /tmp/semcache_load_test.log (progress below every 30s)"
    : > /tmp/semcache_load_test.log   # create it first so tail can follow it immediately
    python3 scripts/load_test.py --api-url "${LB_URL}" --concurrency "${CONCURRENCY}" \
      --duration "${DURATION}" --report-every 30 > /tmp/semcache_load_test.log 2>&1 &
    LOAD_PID=$!
    trap 'kill ${LOAD_PID} 2>/dev/null || true' INT TERM
    monitor_while "${LOAD_PID}" &
    MON_PID=$!
    tail -n +1 -f /tmp/semcache_load_test.log --pid "${LOAD_PID}" || true
    wait "${LOAD_PID}" || true
    kill "${MON_PID}" 2>/dev/null || true
    status_line
    show_history
    echo
    echo "[next] Screenshot VMSS -> Instances and Scaling -> Run history now."
    echo "[next] Then run './scripts/autoscale_demo.sh restore' to put the 60%/25% production thresholds back."
    echo "       (Scale-in back to 1 instance follows ~5-10 min after load stops.)"
    ;;
  stress)
    set_rules "${PROD_SCALE_OUT_CPU}" "${PROD_SCALE_IN_CPU}"
    INSTANCE_ID="$(az vmss list-instances -g "${RESOURCE_GROUP}" -n "${VMSS_NAME}" --query "[0].instanceId" -o tsv)"
    echo "[stress] Burning both vCPUs on instance ${INSTANCE_ID} for ${DURATION}s (synthetic load - label it as such in the report)"
    echo "         Also fires 'alert-high-cpu' (CPU > 75% for 5 min) -> B7 alert evidence + email to the action group."
    az vmss run-command invoke -g "${RESOURCE_GROUP}" -n "${VMSS_NAME}" --instance-id "${INSTANCE_ID}" \
      --command-id RunShellScript \
      --scripts "nohup timeout ${DURATION} sh -c 'for i in 1 2; do (while :; do :; done) & done; wait' >/dev/null 2>&1 &" \
      -o none
    END=$((SECONDS + DURATION + 120))
    while (( SECONDS < END )); do status_line; sleep 30; done
    show_history
    ;;
  restore)
    set_rules "${PROD_SCALE_OUT_CPU}" "${PROD_SCALE_IN_CPU}"
    ;;
  status)
    status_line
    az monitor autoscale rule list -g "${RESOURCE_GROUP}" --autoscale-name "${AUTOSCALE_NAME}" \
      --profile-name "${PROFILE_NAME}" -o table
    show_history
    ;;
  *)
    echo "Usage: $0 {traffic|stress|restore|status}" >&2
    exit 1
    ;;
esac
