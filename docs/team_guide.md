# Verify & test guide for Shahd and Omar

Islam's subscription hosts the project (`rg-cs489-semcache`, Sweden Central). Your access lets you **see everything, start/stop the VMs, and run the experiments**, but not change the infrastructure.

| You can | You can't (ask Islam) |
|---|---|
| Open every resource, metric, alert and log in the Portal | Change networking, IAM, autoscale rules or redeploy |
| Start / stop (deallocate) the VMs, run checks on them | Delete resources |
| Run calibration and benchmarks against the live API | Change the Azure OpenAI deployments |
| Read datasets and upload results to Blob Storage | Access Redis directly (go through the API) |

## 1. Sign in (personal email, no Azure subscription needed)

You are a **guest user** in Islam's Azure directory, invited with your personal email. You don't need your own Azure subscription or credit.

1. Open the invitation email from Microsoft ("... invited you to access applications within their organization") and click **Accept invitation**. Sign in with that same personal email:
   - Outlook / Hotmail / Live address: use your Microsoft account password.
   - Gmail or another address: follow the prompts; Microsoft emails you a one-time code or asks you to create a free Microsoft account for that address.
2. Open <https://portal.azure.com>. Click your profile (top right) → **Switch directory**, and pick **Islam's directory** (not your own "Default Directory").
3. Search for **Resource groups** → `rg-cs489-semcache`. You should see every resource listed in `docs/architecture.md`. If the list is empty, wait 5 minutes (role assignments take a moment) and refresh.

## 2. Open Cloud Shell (no storage needed)

Click the `>_` icon in the Portal → **Bash** → choose **No storage account required** (your access can't create one; the session is temporary). Then:

```bash
git clone https://github.com/lslamAdel/cs489-semantic-caching.git && cd cs489-semantic-caching
pip install --user -r requirements.txt
export LB_URL="http://4.225.74.109"
```

## 3. Verify (read-only, safe any time)

```bash
# Are the VMs running? (start them only if you're going to test - see rule 1 below)
az vmss list-instances -g rg-cs489-semcache -n vmss-semcache-eval-ybfs7t \
  --query "[].{id:instanceId, zone:zones[0], state:provisioningState}" -o table
curl -s "$LB_URL/health" | jq .                         # status, Redis, Managed Identity, zone
./scripts/autoscale_demo.sh status                      # autoscale rules, history, CPU
az role assignment list -g rg-cs489-semcache -o table   # who has which role (B4)
```

In the Portal, check the items in `HANDOFF.md` section 4 (VMSS, load balancer, NSGs, Blob containers, identity roles, Redis, alerts).

## 4. Test

Single requests (a miss, then a hit on the same question):
```bash
T="check-$(whoami)-$(date +%s)"
for i in 1 2; do
  curl -s -X POST "$LB_URL/api/v1/query" -H "Content-Type: application/json" \
    -d "{\"query\":\"What is the best way to learn Python?\",\"mode\":\"semantic_cache\",\"tenant_id\":\"$T\"}" \
    | jq '{cache_hit, similarity_score, total_ms: .latency_ms.total_ms, served_by_instance}'
done
```

Reproduce the calibration (embeddings only, ~3 min, writes a local file only):
```bash
export AZURE_OPENAI_ENDPOINT="https://aoai-semcache-eval-ybfs7t.openai.azure.com/"
export AZURE_OPENAI_CHAT_DEPLOYMENT="gpt-4.1-mini"
export AZURE_STORAGE_ACCOUNT_URL="https://stsemcacheybfs7t.blob.core.windows.net/"
python3 -m experiments.calibrate_threshold --from-blob --output /tmp/my_calibration.json
```
Same data + same seed should give the same τ\* as `experiments/results/calibration_report.json`.

Re-run a benchmark into your own folder (≈25 min, a few cents):
```bash
python3 -m experiments.benchmark --api-url "$LB_URL" --from-blob \
  --output-dir experiments/results/verify_$(whoami)
```

## Rules (so we don't break each other's runs)

1. **Tell the team chat before starting the VMs or a benchmark.** A benchmark empties the shared cache at the start, so two at once corrupt both results.
2. **Never add `--upload-to-blob`** to your verification runs; that overwrites `results/latest/`, which the report uses.
3. **Stop the VMs when you're done** if nobody else is using them: `./scripts/cleanup_azure.sh stop`. They cost money every hour they run.
4. Don't paste keys, tokens or passwords anywhere — the project uses none.
