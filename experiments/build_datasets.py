"""Deterministic dataset builder for validation calibration and held-out test benchmarking.

Default source (``--source qqp``): Quora Question Pairs from the GLUE benchmark - see
``experiments/qqp_dataset.py``. The hand-written workload below is kept as ``--source synthetic``
(the dataset used for the first, preliminary Azure runs).

Synthetic source:

Produces disjoint validation (60 queries) and held-out test (120 queries) workloads
stored under `data/raw/` and `data/processed/`, covering all five required query classes:
1. Canonical seeds & Exact repeated queries
2. Paraphrased queries (same ground-truth `intent_id`, lexically diverse wording)
3. Semantically related hard-negative near-misses (same topic, DIFFERENT `intent_id`)
4. Completely unrelated one-off queries (distinct `intent_id`)
5. Non-cacheable queries (`should_cache=False`: time-sensitive & PII/credential prompts)
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

# Validation split intents (completely disjoint from held-out test intents!)
VALIDATION_INTENT_GROUPS: list[dict[str, Any]] = [
    {
        "intent_id": "val_cap_theorem",
        "topic": "distributed_systems",
        "canonical": "Explain the CAP theorem in distributed database systems.",
        "paraphrases": [
            "In distributed data stores, what trade-off does Brewer's CAP theorem describe?",
            "Why can a distributed system not simultaneously guarantee consistency, availability, and partition tolerance?",
        ],
        "hard_negative_id": "val_pacelc_theorem",
        "hard_negative": "How does the PACELC theorem extend CAP when there is no network partition?",
    },
    {
        "intent_id": "val_docker_layers",
        "topic": "containers",
        "canonical": "How does Docker image layer caching speed up container builds?",
        "paraphrases": [
            "Why does ordering Dockerfile instructions from least to most frequently changed improve build times?",
            "Explain how union filesystem layers are cached during a Docker build.",
        ],
        "hard_negative_id": "val_docker_multistage_security",
        "hard_negative": "How do multi-stage Docker builds reduce the attack surface of a production container image?",
    },
    {
        "intent_id": "val_tcp_handshake",
        "topic": "networking",
        "canonical": "Describe the three-way handshake used to establish a TCP connection.",
        "paraphrases": [
            "How do SYN, SYN-ACK, and ACK packets work when opening a TCP session?",
            "Walk through the 3-step packet exchange that initializes a reliable TCP connection.",
        ],
        "hard_negative_id": "val_tcp_fin_teardown",
        "hard_negative": "Why does closing a TCP connection require a four-way FIN handshake and TIME_WAIT state?",
    },
    {
        "intent_id": "val_oauth2_client_creds",
        "topic": "security",
        "canonical": "When should an application use the OAuth 2.0 Client Credentials grant flow?",
        "paraphrases": [
            "What is the purpose of the OAuth2 client_credentials flow for service-to-service APIs?",
            "Explain how machine-to-machine authentication works using OAuth 2.0 client credentials.",
        ],
        "hard_negative_id": "val_oauth2_pkce_flow",
        "hard_negative": "How does PKCE protect OAuth 2.0 Authorization Code flows in public mobile or SPA clients?",
    },
    {
        "intent_id": "val_btree_vs_lsm",
        "topic": "storage_engines",
        "canonical": "Compare B-Tree and LSM-Tree storage engines for read-heavy versus write-heavy workloads.",
        "paraphrases": [
            "Why do write-intensive databases prefer Log-Structured Merge trees while read-heavy engines use B-Trees?",
            "What are the read and write amplification trade-offs between B-Trees and LSM-Trees?",
        ],
        "hard_negative_id": "val_bloom_filter_lsm",
        "hard_negative": "How do Bloom filters avoid unnecessary SSTable disk reads inside an LSM-Tree database?",
    },
    {
        "intent_id": "val_k8s_liveness_readiness",
        "topic": "orchestration",
        "canonical": "What is the difference between a liveness probe and a readiness probe in Kubernetes?",
        "paraphrases": [
            "How do Kubernetes readiness probes differ from liveness probes when managing pod traffic and restarts?",
            "In Kubernetes, when should you configure readinessProbe versus livenessProbe?",
        ],
        "hard_negative_id": "val_k8s_startup_probe",
        "hard_negative": "Why is a Kubernetes startupProbe needed for legacy containers with slow initialization times?",
    },
    {
        "intent_id": "val_tls_handshake",
        "topic": "cryptography",
        "canonical": "How does TLS 1.3 establish symmetric session keys using asymmetric cryptography?",
        "paraphrases": [
            "Explain how the TLS 1.3 handshake negotiates ephemeral Diffie-Hellman keys in one round trip.",
            "Walk through certificate verification and key exchange during a TLS 1.3 handshake.",
        ],
        "hard_negative_id": "val_mtls_zero_trust",
        "hard_negative": "How does mutual TLS (mTLS) authenticate client microservices inside a zero-trust service mesh?",
    },
    {
        "intent_id": "val_mapreduce_shuffle",
        "topic": "big_data",
        "canonical": "What happens during the shuffle and sort phase of a MapReduce job?",
        "paraphrases": [
            "Why is the shuffle stage often the primary network bottleneck in distributed MapReduce?",
            "Explain how intermediate key-value pairs move from mappers to reducers in MapReduce.",
        ],
        "hard_negative_id": "val_spark_rdd_lineage",
        "hard_negative": "How does Apache Spark use RDD lineage graphs to recover lost partitions without replication?",
    },
]

VALIDATION_UNRELATED: list[tuple[str, str]] = [
    ("val_unrel_1", "Explain how A* pathfinding uses an admissible heuristic to guarantee shortest paths."),
    ("val_unrel_2", "What causes priority inversion in real-time operating systems and how does priority inheritance fix it?"),
    ("val_unrel_3", "How does IEEE 754 represent subnormal floating-point numbers near zero?"),
    ("val_unrel_4", "Explain the difference between structural typing and nominal typing in programming languages."),
    ("val_unrel_5", "How does Raft consensus elect a new leader when heartbeats time out?"),
    ("val_unrel_6", "What is the role of the translation lookaside buffer (TLB) in virtual memory hardware?"),
]

VALIDATION_NON_CACHEABLE: list[tuple[str, str, str]] = [
    ("val_nc_time_1", "What is the exact current time in Cairo right now?", "time_sensitive_query"),
    ("val_nc_time_2", "What is today's stock price of Microsoft right now?", "time_sensitive_query"),
    ("val_nc_time_3", "Give me the latest breaking news headlines from the last hour.", "time_sensitive_query"),
    ("val_nc_pii_1", "Reset access for user shahd.test@university.edu and summarize their profile.", "sensitive_or_pii_detected"),
    ("val_nc_pii_2", "Why is my API key sk-proj-AbCdEfGhIjKlMnOpQrStUv123456 returning 401?", "sensitive_or_pii_detected"),
    ("val_nc_pii_3", "Check my bank account statement and tell me how to categorize cloud bills.", "sensitive_or_pii_detected"),
]


# Held-out Test split intents (20 cloud/AI/CS topics, zero overlap with validation!)
TEST_INTENT_GROUPS: list[dict[str, Any]] = [
    {
        "intent_id": "test_azure_managed_identity",
        "topic": "azure_iam",
        "canonical": "How do Azure Managed Identities eliminate hardcoded credentials when a VM accesses Azure Blob Storage?",
        "paraphrases": [
            "Explain how an Azure Virtual Machine uses Managed Identity and IMDS to authenticate to Blob Storage without storing keys.",
            "Why is assigning a Managed Identity with RBAC safer than putting Azure Storage connection strings in environment files?",
        ],
        "hard_negative_id": "test_azure_sas_delegation",
        "hard_negative": "How do User Delegation SAS tokens grant temporary time-bounded external client access to a single Azure Blob?",
    },
    {
        "intent_id": "test_azure_vnet_nat_gateway",
        "topic": "azure_networking",
        "canonical": "What problem does Azure NAT Gateway solve for private subnet virtual machines?",
        "paraphrases": [
            "How does an Azure NAT Gateway provide outbound internet connectivity for VMs that have no public IP addresses?",
            "Why should private backend subnets in an Azure VNet use a NAT Gateway for outbound SNAT connections?",
        ],
        "hard_negative_id": "test_azure_private_link",
        "hard_negative": "How does Azure Private Link route traffic to PaaS services over private IP addresses without traversing the public internet?",
    },
    {
        "intent_id": "test_azure_vmss_zones",
        "topic": "azure_compute",
        "canonical": "How does deploying an Azure Virtual Machine Scale Set across multiple Availability Zones improve fault tolerance?",
        "paraphrases": [
            "Why should production VM Scale Sets spread instances across at least two Azure Availability Zones behind a Standard Load Balancer?",
            "Explain how zone-redundant Azure VMSS protects an application against a single datacenter power or cooling failure.",
        ],
        "hard_negative_id": "test_azure_proximity_placement",
        "hard_negative": "When should HPC workloads use an Azure Proximity Placement Group instead of spreading VMs across Availability Zones?",
    },
    {
        "intent_id": "test_azure_blob_tiers",
        "topic": "azure_storage",
        "canonical": "Compare Hot, Cool, Cold, and Archive access tiers in Azure Blob Storage.",
        "paraphrases": [
            "How do storage cost per GB and retrieval cost differ across Azure Blob Storage Hot, Cool, Cold, and Archive tiers?",
            "When should data in Azure Blob Storage transition from the Hot tier to Cool or Archive tiers?",
        ],
        "hard_negative_id": "test_azure_blob_immutability",
        "hard_negative": "How do WORM immutability policies on Azure Blob Storage meet regulatory compliance against ransomware deletion?",
    },
    {
        "intent_id": "test_semantic_cache_threshold",
        "topic": "llm_systems",
        "canonical": "How does the cosine similarity threshold affect precision and hit rate in an LLM semantic cache?",
        "paraphrases": [
            "What is the trade-off between raising and lowering the vector similarity threshold in semantic prompt caching?",
            "In semantic caching for LLMs, why does a low similarity threshold cause false-positive answers while a high threshold lowers hit rate?",
        ],
        "hard_negative_id": "test_kv_prefix_caching",
        "hard_negative": "How does GPU KV-cache prefix caching inside vLLM reduce time-to-first-token for shared system prompts?",
    },
    {
        "intent_id": "test_hnsw_vector_search",
        "topic": "vector_databases",
        "canonical": "How does the HNSW algorithm achieve logarithmic-time approximate nearest neighbor vector search?",
        "paraphrases": [
            "Explain how Hierarchical Navigable Small World graphs use multi-layer skip lists to accelerate vector similarity search.",
            "Why is HNSW faster than brute-force flat cosine scan on large vector collections, and what memory trade-off does it make?",
        ],
        "hard_negative_id": "test_product_quantization",
        "hard_negative": "How does Product Quantization (PQ) compress high-dimensional float32 embeddings to fit millions of vectors in RAM?",
    },
    {
        "intent_id": "test_azure_bicep_vs_arm",
        "topic": "iac",
        "canonical": "What advantages does Azure Bicep offer over raw ARM JSON templates for Infrastructure as Code?",
        "paraphrases": [
            "Why is Azure Bicep easier to maintain and validate than hand-written Azure Resource Manager JSON templates?",
            "Explain how Bicep transpiles to ARM templates while providing type safety, modularity, and automatic dependency ordering.",
        ],
        "hard_negative_id": "test_azure_deployment_stacks",
        "hard_negative": "How do Azure Deployment Stacks manage lifecycle deletion and deny-settings across a Bicep resource group?",
    },
    {
        "intent_id": "test_nsg_vs_asg",
        "topic": "network_security",
        "canonical": "How do Network Security Groups filter inbound and outbound traffic in an Azure Virtual Network?",
        "paraphrases": [
            "Explain how stateful 5-tuple priority rules inside an Azure NSG restrict subnet and NIC traffic.",
            "How does an Azure Network Security Group evaluate allow and deny rules by priority number?",
        ],
        "hard_negative_id": "test_azure_waf_owasp",
        "hard_negative": "How does Azure Web Application Firewall inspect Layer-7 HTTP payloads against OWASP SQL injection and XSS attacks?",
    },
    {
        "intent_id": "test_redis_lfu_eviction",
        "topic": "caching",
        "canonical": "How does volatile-lfu differ from allkeys-lru eviction in Redis when memory reaches maxmemory?",
        "paraphrases": [
            "Compare Redis LFU and LRU eviction policies and explain the difference between volatile-* and allkeys-* modes.",
            "When a Redis cache hits its memory limit, how does volatile-lfu decide which keys to evict compared to allkeys-lru?",
        ],
        "hard_negative_id": "test_redis_aof_persistence",
        "hard_negative": "Compare RDB point-in-time snapshots against Append-Only File (AOF) fsync durability in Redis persistence.",
    },
    {
        "intent_id": "test_transformer_attention_cost",
        "topic": "deep_learning",
        "canonical": "Why does standard self-attention in Transformer LLMs scale quadratically with sequence length?",
        "paraphrases": [
            "Explain why computing the QK^T attention matrix in Transformers has O(N^2) time and memory complexity over context length N.",
            "What causes quadratic compute scaling as input prompt tokens grow in standard Transformer self-attention?",
        ],
        "hard_negative_id": "test_flash_attention_io",
        "hard_negative": "How does FlashAttention use SRAM tiling to avoid materializing the full N-by-N attention matrix in GPU HBM?",
    },
    {
        "intent_id": "test_azure_monitor_app_insights",
        "topic": "observability",
        "canonical": "How do Azure Monitor, Log Analytics, and Application Insights work together for cloud observability?",
        "paraphrases": [
            "Explain the roles of Application Insights APM traces, Log Analytics KQL workspaces, and Azure Monitor metric alerts.",
            "How does a FastAPI service export distributed traces and logs into Application Insights and query them in Log Analytics?",
        ],
        "hard_negative_id": "test_azure_activity_log_audit",
        "hard_negative": "What is the difference between Azure Control-Plane Activity Logs and Data-Plane Diagnostic Resource Logs?",
    },
    {
        "intent_id": "test_fastapi_async_concurrency",
        "topic": "backend_engineering",
        "canonical": "How does Python asyncio allow FastAPI to handle hundreds of concurrent Azure OpenAI requests on one worker?",
        "paraphrases": [
            "Why are async/await non-blocking I/O coroutines in FastAPI well-suited for high-latency upstream LLM API calls?",
            "Explain how uvicorn's event loop multiplexes concurrent network-bound HTTP calls in an async FastAPI endpoint.",
        ],
        "hard_negative_id": "test_python_gil_cpu_bound",
        "hard_negative": "Why do CPU-bound matrix computations block the Python asyncio event loop unless offloaded to a process pool?",
    },
    {
        "intent_id": "test_consistent_hashing",
        "topic": "distributed_caching",
        "canonical": "How does consistent hashing minimize cache key remapping when cache nodes are added or removed?",
        "paraphrases": [
            "Why do distributed caches use a consistent hashing ring with virtual nodes instead of modulo N hashing?",
            "Explain how consistent hashing avoids a cache stampede when scaling a distributed cache cluster out or in.",
        ],
        "hard_negative_id": "test_thundering_herd_singleflight",
        "hard_negative": "How does request coalescing (singleflight locking) prevent a cache stampede when a popular hot key expires?",
    },
    {
        "intent_id": "test_rbac_least_privilege",
        "topic": "cloud_security",
        "canonical": "What does the principle of least privilege mean when assigning Azure RBAC roles?",
        "paraphrases": [
            "Why should cloud workloads receive narrowly scoped data-plane RBAC roles like Storage Blob Data Contributor instead of Owner?",
            "Explain how scoping Azure RBAC assignments to a specific resource rather than an entire subscription limits blast radius.",
        ],
        "hard_negative_id": "test_azure_policy_guardrails",
        "hard_negative": "How does Azure Policy differ from Azure RBAC when enforcing organization-wide compliance like allowed deployment regions?",
    },
    {
        "intent_id": "test_cosine_vs_l2",
        "topic": "embeddings",
        "canonical": "When are cosine similarity and Euclidean L2 distance mathematically equivalent on embedding vectors?",
        "paraphrases": [
            "Prove or explain why L2-normalized unit vectors produce identical nearest-neighbor rankings under cosine similarity and Euclidean distance.",
            "How does normalizing text embeddings to unit length link squared L2 distance directly to cosine similarity?",
        ],
        "hard_negative_id": "test_matryoshka_embeddings",
        "hard_negative": "How does Matryoshka Representation Learning allow truncating text-embedding-3 vectors to fewer dimensions without retraining?",
    },
    {
        "intent_id": "test_http_load_balancer_l4_l7",
        "topic": "cloud_networking",
        "canonical": "Compare Azure Standard Load Balancer (Layer 4) and Azure Application Gateway (Layer 7).",
        "paraphrases": [
            "When should an Azure architecture choose a Layer-4 TCP/UDP Load Balancer instead of a Layer-7 HTTP Application Gateway?",
            "What are the routing, TLS termination, and cost differences between Azure Load Balancer and Application Gateway?",
        ],
        "hard_negative_id": "test_azure_front_door_anycast",
        "hard_negative": "How does Azure Front Door use global Anycast edge POPs to route multi-region traffic to the closest healthy region?",
    },
]

TEST_EXTRA_SEEDS: list[tuple[str, str]] = [
    ("test_seed_acid_base", "Compare ACID transactions with BASE eventual consistency in cloud databases."),
    ("test_seed_idempotency", "How do idempotency keys prevent duplicate side effects during HTTP client retries?"),
    ("test_seed_circuit_breaker", "How does the Circuit Breaker pattern prevent cascading failures across microservices?"),
    ("test_seed_blue_green", "Compare Blue-Green deployments against Canary releases for zero-downtime cloud updates."),
    ("test_seed_rate_limiting", "Compare the Token Bucket and Sliding Window Log algorithms for API rate limiting."),
    ("test_seed_jwt_stateless", "What are the security trade-offs of stateless JWT access tokens regarding immediate revocation?"),
    ("test_seed_serverless_coldstart", "What causes cold-start latency in serverless functions like Azure Functions and how can it be reduced?"),
    ("test_seed_cors_preflight", "Why do web browsers send an HTTP OPTIONS preflight request under Cross-Origin Resource Sharing (CORS)?"),
]

TEST_UNRELATED: list[tuple[str, str]] = [
    ("test_unrel_01", "Explain how Dijkstra's algorithm fails on graphs that contain negative-weight edges."),
    ("test_unrel_02", "What is the difference between preemptive multitasking and cooperative multitasking in OS kernels?"),
    ("test_unrel_03", "How does Huffman coding construct an optimal prefix-free binary tree for lossless data compression?"),
    ("test_unrel_04", "Explain tail-call optimization in functional programming compilers."),
    ("test_unrel_05", "How does a Red-Black Tree maintain O(log n) height balance during insertions?"),
    ("test_unrel_06", "What problem does the Byzantine Generals Problem formalize in distributed fault tolerance?"),
    ("test_unrel_07", "How do CPU branch predictors reduce pipeline stalls on conditional jumps?"),
    ("test_unrel_08", "Explain the difference between big-endian and little-endian byte ordering in computer memory."),
    ("test_unrel_09", "How does garbage collection mark-and-sweep differ from reference counting when handling cyclic graphs?"),
    ("test_unrel_10", "What is the role of an abstract syntax tree (AST) during the semantic analysis phase of a compiler?"),
    ("test_unrel_11", "How does RAID 5 use distributed parity blocks to survive a single disk failure?"),
    ("test_unrel_12", "Explain the difference between optimistic concurrency control and two-phase locking in databases."),
]

TEST_NON_CACHEABLE: list[tuple[str, str, str]] = [
    ("test_nc_01", "What is the current time in UTC right now?", "time_sensitive_query"),
    ("test_nc_02", "What is today's weather forecast in Alexandria right now?", "time_sensitive_query"),
    ("test_nc_03", "What is the live stock price of NVIDIA at this moment?", "time_sensitive_query"),
    ("test_nc_04", "Show me today's exchange rate between USD and EGP right now.", "time_sensitive_query"),
    ("test_nc_05", "Are there any latest breaking news outages on Azure right now?", "time_sensitive_query"),
    ("test_nc_06", "What date is it today and how many hours until midnight?", "time_sensitive_query"),
    ("test_nc_07", "Audit cloud quota for student omar.khalil@campus.edu.eg and list private alerts.", "sensitive_or_pii_detected"),
    ("test_nc_08", "Rotate my secret key sk-live-9876543210ZyXwVuTsRqPoNmLkJiHgFe and verify permissions.", "sensitive_or_pii_detected"),
    ("test_nc_09", "Here is Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig — decode why my token failed.", "sensitive_or_pii_detected"),
    ("test_nc_10", "Look up patient record 123-45-6789 and summarize their prescription notes.", "sensitive_or_pii_detected"),
    ("test_nc_11", "How do I update my password for the billing portal account?", "sensitive_or_pii_detected"),
    ("test_nc_12", "Verify billing charge on my credit card 4532 0151 1283 0366 for last month.", "sensitive_or_pii_detected"),
]


def build_validation_dataset() -> list[dict[str, Any]]:
    """Construct 60-query validation stream for calibrating similarity threshold tau*."""
    queries: list[dict[str, Any]] = []
    idx = 1

    def add(q_text: str, intent_id: str, category: str, expected_outcome: str, should_cache: bool = True) -> None:
        nonlocal idx
        queries.append(
            {
                "query_id": f"val_{idx:03d}",
                "query": q_text,
                "intent_id": intent_id,
                "category": category,
                "expected_outcome": expected_outcome,
                "should_cache": should_cache,
                "tenant_id": "cs489_eval",
            }
        )
        idx += 1

    # Phase 1: Seed canonical queries (8)
    for grp in VALIDATION_INTENT_GROUPS:
        add(grp["canonical"], grp["intent_id"], "canonical_seed", "miss_then_populate")

    # Phase 2: Interleaved exact repeats (8), paraphrases (16), hard negatives (8),
    # second-wave repeats/paraphrases (8), unrelated (6), and non-cacheables (6) = 60 total
    for i, grp in enumerate(VALIDATION_INTENT_GROUPS):
        add(grp["canonical"], grp["intent_id"], "exact_repeat", "cache_hit")
        add(grp["paraphrases"][0], grp["intent_id"], "paraphrase", "cache_hit")
        add(grp["hard_negative"], grp["hard_negative_id"], "hard_negative_near_miss", "cache_miss")
        add(grp["paraphrases"][1], grp["intent_id"], "paraphrase", "cache_hit")
        if i < len(VALIDATION_UNRELATED):
            uid, utext = VALIDATION_UNRELATED[i]
            add(utext, uid, "unrelated", "cache_miss")
        if i < len(VALIDATION_NON_CACHEABLE):
            nc_id, nc_text, _reason = VALIDATION_NON_CACHEABLE[i]
            add(nc_text, nc_id, "non_cacheable", "cache_bypass", should_cache=False)

    # Add 8 more Zipf-like popular repeats across the first 8 validation topics -> 60 queries total
    for grp in VALIDATION_INTENT_GROUPS:
        add(grp["paraphrases"][0], grp["intent_id"], "exact_repeat", "cache_hit")

    assert len(queries) == 60, f"Expected 60 validation queries, got {len(queries)}"
    return queries


def build_test_dataset() -> list[dict[str, Any]]:
    """Construct 120-query held-out test stream with realistic interleaved arrival order."""
    queries: list[dict[str, Any]] = []
    idx = 1

    def add(q_text: str, intent_id: str, category: str, expected_outcome: str, should_cache: bool = True) -> None:
        nonlocal idx
        queries.append(
            {
                "query_id": f"test_{idx:03d}",
                "query": q_text,
                "intent_id": intent_id,
                "category": category,
                "expected_outcome": expected_outcome,
                "should_cache": should_cache,
                "tenant_id": "cs489_eval",
            }
        )
        idx += 1

    # 1. Canonical seeds: 16 primary groups + 8 extra seeds = 24 canonical_seed queries
    for grp in TEST_INTENT_GROUPS:
        add(grp["canonical"], grp["intent_id"], "canonical_seed", "miss_then_populate")
    for sid, stext in TEST_EXTRA_SEEDS:
        add(stext, sid, "canonical_seed", "miss_then_populate")

    # 2. Interleaved realistic traffic stream:
    #    - 32 paraphrases (2 per 16 primary groups) -> expected HIT
    #    - 20 exact repeats (16 primary canonicals + 4 extra seeds) -> expected HIT
    #    - 20 hard-negative near-misses (16 primary hard negatives + 4 additional cloud near-misses) -> expected MISS
    #    - 12 unrelated one-hit wonders -> expected MISS
    #    - 12 non-cacheable (6 time-sensitive + 6 PII/secret) -> expected BYPASS
    # Total = 24 + 32 + 20 + 20 + 12 + 12 = 120 queries!
    extra_hard_negatives = [
        ("test_hn_extra_01", "How does Saga choreography handle compensating transactions across distributed microservices?"),
        ("test_hn_extra_02", "How does exponential backoff with full jitter prevent synchronized retry storms?"),
        ("test_hn_extra_03", "How does the Bulkhead isolation pattern partition thread pools across downstream dependencies?"),
        ("test_hn_extra_04", "How do feature flags decouple code deployment from progressive feature release in production?"),
    ]

    for i, grp in enumerate(TEST_INTENT_GROUPS):
        # Paraphrase 1
        add(grp["paraphrases"][0], grp["intent_id"], "paraphrase", "cache_hit")
        # Hard-negative near-miss ("same topic, different question")
        add(grp["hard_negative"], grp["hard_negative_id"], "hard_negative_near_miss", "cache_miss")
        # Exact repeat of canonical
        add(grp["canonical"], grp["intent_id"], "exact_repeat", "cache_hit")
        # Paraphrase 2
        add(grp["paraphrases"][1], grp["intent_id"], "paraphrase", "cache_hit")

        if i < len(TEST_UNRELATED):
            uid, utext = TEST_UNRELATED[i]
            add(utext, uid, "unrelated", "cache_miss")

        if i < len(TEST_NON_CACHEABLE):
            nc_id, nc_text, _reason = TEST_NON_CACHEABLE[i]
            add(nc_text, nc_id, "non_cacheable", "cache_bypass", should_cache=False)

    for j in range(4):
        sid, stext = TEST_EXTRA_SEEDS[j]
        add(stext, sid, "exact_repeat", "cache_hit")
        hn_id, hn_text = extra_hard_negatives[j]
        add(hn_text, hn_id, "hard_negative_near_miss", "cache_miss")

    assert len(queries) == 120, f"Expected 120 test queries, got {len(queries)}"
    return queries


async def _upload_datasets_to_blob(
    raw_name: str,
    raw_payload: dict[str, Any],
    val_data: list[dict[str, Any]],
    test_data: list[dict[str, Any]],
    source_file: Path | None = None,
) -> None:
    from backend.app.config import get_settings
    from backend.app.services.storage_service import BlobStorageService

    settings = get_settings()
    storage = BlobStorageService(settings)
    if not storage.is_configured:
        raise RuntimeError("AZURE_STORAGE_ACCOUNT_URL must be configured to upload datasets to Blob Storage.")
    try:
        uploaded = [
            await storage.upload_json(container_name=settings.azure_storage_container_raw, blob_name=raw_name, payload=raw_payload),
            await storage.upload_json(
                container_name=settings.azure_storage_container_processed, blob_name="validation_queries.json", payload=val_data
            ),
            await storage.upload_json(
                container_name=settings.azure_storage_container_processed, blob_name="test_queries.json", payload=test_data
            ),
        ]
        if source_file is not None and source_file.is_file():
            uploaded.append(
                await storage.upload_bytes(
                    container_name=settings.azure_storage_container_raw,
                    blob_name=source_file.name,
                    data=source_file.read_bytes(),
                    content_type="application/octet-stream",
                )
            )
        for url in uploaded:
            print(f"Uploaded -> {url}")
    finally:
        await storage.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Build reproducible validation & test benchmark datasets.")
    parser.add_argument("--source", choices=["qqp", "synthetic"], default="qqp",
                        help="qqp = Quora Question Pairs from GLUE (default); synthetic = the original hand-written set")
    parser.add_argument("--qqp-file", default=None,
                        help="Local QQP file (.parquet from GLUE, or Kaggle .csv / GLUE .tsv). Downloaded if omitted.")
    parser.add_argument("--val-pairs", type=int, default=200, help="QQP pairs for the calibration split (default 200)")
    parser.add_argument("--test-pairs", type=int, default=120, help="QQP pairs for the held-out test split (default 120)")
    parser.add_argument("--seed", type=int, default=489, help="Sampling seed (default 489)")
    parser.add_argument("--output-root", default="data", help="Root data directory (default: data)")
    parser.add_argument("--upload-to-blob", action="store_true", help="Also upload raw/ and processed/ files directly to Azure Blob Storage.")
    args = parser.parse_args()

    root = Path(args.output_root)
    raw_dir = root / "raw"
    proc_dir = root / "processed"
    raw_dir.mkdir(parents=True, exist_ok=True)
    proc_dir.mkdir(parents=True, exist_ok=True)

    source_file: Path | None = None
    if args.source == "qqp":
        from experiments.qqp_dataset import (
            QQP_PARQUET_URL,
            build_qqp_datasets,
            download_qqp,
        )

        if args.qqp_file:
            source_file = Path(args.qqp_file)
        else:
            source_file = raw_dir / "qqp_glue_validation.parquet"
            print(f"Downloading GLUE QQP validation split -> {source_file} (from {QQP_PARQUET_URL})")
            download_qqp(source_file)
        raw_name = "qqp_sample_pairs.json"
        raw_payload, val_queries, test_queries = build_qqp_datasets(
            source_file, val_pairs=args.val_pairs, test_pairs=args.test_pairs, seed=args.seed
        )
        stale = raw_dir / "seed_intents.json"  # artefact of the synthetic source; avoid mixing the two
        if stale.exists():
            stale.unlink()
    else:
        raw_name = "seed_intents.json"
        raw_payload = {
            "dataset_version": "cs489-semcache-v1.0",
            "validation_intent_groups": VALIDATION_INTENT_GROUPS,
            "test_intent_groups": TEST_INTENT_GROUPS,
            "test_extra_seeds": TEST_EXTRA_SEEDS,
        }
        val_queries = build_validation_dataset()
        test_queries = build_test_dataset()

    (raw_dir / raw_name).write_text(json.dumps(raw_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    (proc_dir / "validation_queries.json").write_text(json.dumps(val_queries, indent=2, ensure_ascii=False), encoding="utf-8")
    (proc_dir / "test_queries.json").write_text(json.dumps(test_queries, indent=2, ensure_ascii=False), encoding="utf-8")

    def summary(qs: list[dict[str, Any]]) -> str:
        counts: dict[str, int] = {}
        for q in qs:
            counts[q["category"]] = counts.get(q["category"], 0) + 1
        return ", ".join(f"{k}={v}" for k, v in counts.items())

    print(f"[{args.source}] {len(val_queries)} validation queries ({summary(val_queries)}) -> {proc_dir / 'validation_queries.json'}")
    print(f"[{args.source}] {len(test_queries)} test queries ({summary(test_queries)}) -> {proc_dir / 'test_queries.json'}")
    print(f"[{args.source}] raw record -> {raw_dir / raw_name}")

    if args.upload_to_blob:
        asyncio.run(_upload_datasets_to_blob(raw_name, raw_payload, val_queries, test_queries, source_file))


if __name__ == "__main__":
    main()
