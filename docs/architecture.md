# Azure Architecture & Security Design (`infrastructure/main.bicep`)

>Every diagram and component documented here corresponds 1-to-1 to the resources declared in [`infrastructure/main.bicep`](../infrastructure/main.bicep) and executed by [`backend/app/`](../backend/app/).

## 1. Deployment Topology Diagram

The report diagram is [`architecture.drawio`](architecture.drawio): open it in draw.io (app.diagrams.net), which uses draw.io's built-in Azure icons and the real deployed names, region (Sweden Central), zones and subnets. Export it with *File -> Export as -> PNG* for the report. The Mermaid sketch below shows the same topology.

```mermaid
flowchart TB
    Client(["External Client / Benchmark Runner"])
    Admin(["Team Admin Workstation<br/>(Restricted /32 IPv4 Only)"])

    subgraph RG["Resource Group: rg-cs489-semcache (Sweden Central - swedencentral)"]
        PIP_LB["Public IP: pip-lb (Standard, Zone-Redundant AZ 1 & 2)"]
        LB["Standard Azure Load Balancer: lb-semcache<br/>Rule: TCP 80 -> 8000 | Probe: HTTP GET /health:8000"]

        subgraph VNet["Azure Virtual Network: vnet-semcache (10.48.0.0/16)"]
            subgraph AdminSubnet["snet-public-admin (10.48.1.0/24) + nsg-admin"]
                AdminGate["Admin Jump Subnet<br/>NSG Priority 100: Allow TCP 22 from adminAllowedCidr<br/>NSG Priority 200: Deny TCP 22 from *"]
            end

            subgraph AppSubnet["snet-private-app (10.48.2.0/24, defaultOutboundAccess=false) + nsg-app"]
                subgraph VMSS["Virtual Machine Scale Set: vmss-semcache (Ubuntu 24.04 LTS, Standard_E2as_v5)"]
                    VM_Z1["Instance 0 — Availability Zone 1<br/>32 GiB StandardSSD_LRS + FastAPI :8000"]
                    VM_Z2["Instance 1 — Availability Zone 2<br/>32 GiB StandardSSD_LRS + FastAPI :8000"]
                end
            end

            subgraph DataSubnet["snet-private-data (10.48.3.0/24, defaultOutboundAccess=false)"]
                DataNet["Reserved Private Endpoint Subnet"]
            end
        end

        NAT["Azure NAT Gateway: nat-semcache + pip-nat<br/>Deterministic Outbound SNAT for snet-private-app"]
        MI["User-Assigned Managed Identity: id-semcache<br/>(Attached to VMSS — Zero Secrets on Disk)"]

        subgraph PaaS["Managed Azure AI, Vector Cache, Storage & Monitoring"]
            Redis["Azure Managed Redis: Balanced_B0 (TLS 1.2+, Port 10000)<br/>RediSearch HNSW Cosine Index + per-entry TTL (NoEviction) + Entra ID Auth"]
            AOAI["Azure OpenAI (Microsoft Foundry): S0 (disableLocalAuth=true)<br/>Deployments: gpt-4.1-mini (2025-04-14) & text-embedding-3-small"]
            Storage["Azure StorageV2 (Hot, Standard_LRS, Versioning On)<br/>allowBlobPublicAccess=false | Containers: raw, processed, results"]
            Obs["Log Analytics Workspace + Application Insights<br/>+ Autoscale Profile + 2 Azure Monitor Metric Alerts"]
        end
    end

    Client -->|"HTTP :80"| PIP_LB --> LB
    LB -->|"TCP :8000"| VM_Z1
    LB -->|"TCP :8000"| VM_Z2
    Admin -.->|"SSH :22 (/32 only)"| AdminGate -.->|"Internal :22"| AppSubnet
    AppSubnet -->|"Outbound HTTPS :443 / :10000"| NAT
    VM_Z1 -.->|"IMDS OAuth2"| MI
    VM_Z2 -.->|"IMDS OAuth2"| MI
    MI -->|"Cognitive Services OpenAI User"| AOAI
    MI -->|"Entra Access Policy"| Redis
    MI -->|"Storage Blob Data Contributor"| Storage
    MI -->|"Monitoring Metrics Publisher"| Obs
    Obs -.->|"Autoscale 1..2 VMs on CPU > 60%"| VMSS
```

## 2. Key Engineering Justifications (Defensible in Instructor Q&A)

### Compute (`B2` & `B6`): Why `Standard_E2as_v5` on Ubuntu 24.04 LTS VMSS?
- Our FastAPI service performs I/O-bound orchestration (async HTTPS requests to Azure OpenAI and async TLS socket queries to Azure Managed Redis) rather than local GPU matrix multiplication.
- A 2-vCPU Linux instance gives ample concurrency for the two `uvicorn` workers, and two of them (1 -> 2 autoscale) fit exactly inside the 4-vCPU Azure for Students regional quota.
- **Why not a cheaper B-series size?** We tried them first (Dec 2026, `swedencentral`): `Standard_B2ats_v2` and `Standard_B2als_v2` failed with `ZonalAllocationFailed` (Azure had no spare capacity for those sizes in the zone), and `Standard_B2s` returned `SkuNotAvailable` (blocked for the subscription). `az vm list-skus` showed the v3/v4 generations blocked and the v5+ sizes open, so we chose the 2-vCPU `Standard_E2as_v5` (16 GiB). It costs more per hour than a B-series VM but is negligible against the credit when deallocated overnight.
- Deploying as a **Uniform Zonal VMSS across Availability Zones `1` and `2`** satisfies both **`B2`** (real Linux VM compute with Ubuntu 24.04 image, SSH ED25519 key, 32 GiB Standard SSD Managed Disk, and `cloud-init` user data) and **`B6`** (horizontal scaling behind a Standard Load Balancer across 2+ AZs).

### Networking (`B5`): Why `defaultOutboundAccess: false` + Azure NAT Gateway + Strict NSGs?
- Every VMSS instance resides in `snet-private-app` (`10.48.2.0/24`) with **no public IP attached to any VM NIC** and `defaultOutboundAccess: false`.
- **Inbound path:** Public clients can only reach the zone-redundant Standard Load Balancer frontend IP on TCP `80`, which forwards exclusively to port `8000` on healthy backend instances passing `/health`. Direct SSH from `0.0.0.0/0` is explicitly blocked.
- **Outbound path:** Outbound HTTPS calls from `snet-private-app` to Azure OpenAI, Managed Redis, Blob Storage, and Azure Monitor egress deterministically through **Azure NAT Gateway** (`nat-semcache`), preventing SNAT port exhaustion under concurrent LLM requests.

### Identity & Least-Privilege Security (`B4`): How Zero-Secret Auth Works
- `openAiAccount` sets `disableLocalAuth: true` and `managedRedisDb` sets `accessKeysAuthentication: 'Disabled'`, forcing passwordless Microsoft Entra ID tokens.
- On startup, `DefaultAzureCredential` inside [`llm_service.py`](../backend/app/services/llm_service.py), [`storage_service.py`](../backend/app/services/storage_service.py), and [`redis_cache.py`](../backend/app/cache/redis_cache.py) requests short-lived bearer tokens from the Azure Instance Metadata Service (`169.254.169.254`) for the User-Assigned Managed Identity (`id-semcache`), scoped strictly to:
  1. `Cognitive Services OpenAI User` on the project's Azure OpenAI resource.
  2. `Storage Blob Data Contributor` on the project's Storage Account.
  3. `Monitoring Metrics Publisher` on the project's Application Insights resource.
  4. Data Owner access policy on the project's Azure Managed Redis database.

### Semantic Cache Safety Boundaries (Section 7)
1. **Cross-Tenant & User Isolation:** [`build_scope_key()`](../backend/app/cache/base.py) hashes `(tenant_id, scope, user_id, model_deployment, embedding_deployment, prompt_version, system_prompt)`. Two tenants—or two prompt/model versions—never share a vector partition.
2. **Non-Cacheable Guardrails:** [`evaluate_cache_eligibility()`](../backend/app/services/guardrails.py) bypasses the cache for real-time/ephemeral queries (*"current time"*, *"live stock price"*, *"today's weather"*) and PII/credentials (emails, SSNs, Luhn-verified payment cards, `sk-*` / `Bearer` tokens).
3. **Capacity & Staleness Control:** Every entry enforces a configurable TTL (`EXPIRE` in Redis, epoch check in memory). Azure Managed Redis runs with `evictionPolicy: NoEviction`, which RediSearch requires, so staleness and size are bounded by TTL. The in-memory fallback cache adds frequency-aware LFU eviction at `cache_max_entries` (motivated by Biton & Friedman, 2026). Capacity-pressure eviction was not exercised in the benchmarks (the cache never filled) and is listed as future work.
