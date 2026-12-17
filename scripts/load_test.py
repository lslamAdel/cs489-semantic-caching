"""Concurrent HTTP load generator to demonstrate Azure VMSS Autoscale & AZ Balancing (Rubric B6).

Sends concurrent requests against the Azure Load Balancer public IP, prints the distribution
of `served_by_instance` and `availability_zone` across VMSS instances, and sustains load
long enough to trigger Azure Monitor Autoscale rules when desired.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import time
from collections import Counter

from experiments.http_client import get_json, load_query_dataset, post_json


def _worker_task(api_url: str, query_text: str) -> tuple[str, str, bool, float]:
    t0 = time.perf_counter()
    resp = post_json(
        api_url,
        "/api/v1/query",
        {"query": query_text, "mode": "semantic_cache", "tenant_id": "load_test"},
        timeout=45.0,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return (
        str(resp.get("served_by_instance", "unknown")),
        str(resp.get("availability_zone", "unknown")),
        bool(resp.get("cache_hit", False)),
        elapsed_ms,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run concurrent load test against Azure Load Balancer / VMSS.")
    parser.add_argument("--api-url", required=True, help="Azure Load Balancer URL, e.g. http://<LB_PUBLIC_IP>")
    parser.add_argument("--concurrency", type=int, default=16, help="Number of concurrent worker threads")
    parser.add_argument("--requests", type=int, default=200, help="Total requests to send")
    parser.add_argument("--dataset", default="data/processed/test_queries.json")
    args = parser.parse_args()

    health = get_json(args.api_url, "/health")
    print(f"Connected to {args.api_url} (initial probe instance={health.get('instance_name')}, zone={health.get('availability_zone')})")

    queries = [item["query"] for item in load_query_dataset(args.dataset) if item.get("should_cache", True)]
    workload = [queries[i % len(queries)] for i in range(args.requests)]

    instance_counts: Counter[str] = Counter()
    zone_counts: Counter[str] = Counter()
    hits = 0
    latencies: list[float] = []

    t_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(_worker_task, args.api_url, q) for q in workload]
        for idx, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
            inst, zone, is_hit, lat = fut.result()
            instance_counts[inst] += 1
            zone_counts[zone] += 1
            if is_hit:
                hits += 1
            latencies.append(lat)
            if idx % 25 == 0 or idx == args.requests:
                print(f"[{idx}/{args.requests}] hits={hits} instances={dict(instance_counts)} zones={dict(zone_counts)}")

    wall_s = time.perf_counter() - t_start
    print("\n=== Load & Multi-AZ Distribution Summary (Rubric B6 Evidence) ===")
    print(f"Total Requests     : {args.requests} in {wall_s:.2f}s ({args.requests / max(0.01, wall_s):.1f} req/s)")
    print(f"Semantic Cache Hits: {hits}/{args.requests} ({hits / args.requests * 100:.1f}%)")
    print(f"Mean Client Latency: {sum(latencies) / len(latencies):.1f} ms")
    print(f"VMSS Instance Split: {dict(instance_counts)}")
    print(f"Availability Zones : {dict(zone_counts)}")


if __name__ == "__main__":
    main()
