"""Concurrent HTTP load generator to demonstrate Azure VMSS Autoscale & AZ Balancing (Rubric B6).

Sends concurrent requests against the Azure Load Balancer public IP for a fixed duration
(or a fixed number of requests), tolerates individual request errors (e.g. Azure OpenAI 429
rate limits), and prints every 15 s which VMSS instances / Availability Zones served traffic,
so a newly scaled-out instance becomes visible in the output.

Usage (from the repository root):
    python3 scripts/load_test.py --api-url "$LB_URL" --concurrency 32 --duration 480
    python3 scripts/load_test.py --api-url "$LB_URL" --requests 500
"""

from __future__ import annotations

import argparse
import itertools
import sys
import threading
import time
from collections import Counter
from pathlib import Path

# Allow `python3 scripts/load_test.py` from the repo root (scripts/ is not a package)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from experiments.http_client import (
    get_json,
    load_query_dataset,
    post_json,
)


class _Stats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sent = 0
        self.ok = 0
        self.hits = 0
        self.errors: Counter[str] = Counter()
        self.instances: Counter[str] = Counter()
        self.zones: Counter[str] = Counter()
        self.latencies: list[float] = []

    def record_ok(self, inst: str, zone: str, hit: bool, lat_ms: float) -> None:
        with self.lock:
            self.sent += 1
            self.ok += 1
            self.hits += int(hit)
            self.instances[inst] += 1
            self.zones[zone] += 1
            self.latencies.append(lat_ms)

    def record_error(self, kind: str) -> None:
        with self.lock:
            self.sent += 1
            self.errors[kind] += 1


def _classify_error(exc: Exception) -> str:
    text = str(exc)
    if text.startswith("HTTP "):
        return text.split(" ", 2)[1]  # status code
    return type(exc).__name__


def _worker(api_url: str, queries: list[str], counter: itertools.count, stop: threading.Event,
            max_requests: int, stats: _Stats) -> None:
    while not stop.is_set():
        idx = next(counter)
        if max_requests and idx >= max_requests:
            return
        query = queries[idx % len(queries)]
        t0 = time.perf_counter()
        try:
            resp = post_json(
                api_url,
                "/api/v1/query",
                {"query": query, "mode": "semantic_cache", "tenant_id": "load_test"},
                timeout=45.0,
            )
            stats.record_ok(
                str(resp.get("served_by_instance", "unknown")),
                str(resp.get("availability_zone", "unknown")),
                bool(resp.get("cache_hit", False)),
                (time.perf_counter() - t0) * 1000.0,
            )
        except Exception as exc:  # noqa: BLE001 - keep load going even when single requests fail
            stats.record_error(_classify_error(exc))
            time.sleep(0.2)


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(p / 100.0 * (len(ordered) - 1))))
    return ordered[k]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run concurrent load test against Azure Load Balancer / VMSS.")
    parser.add_argument("--api-url", "--endpoint", dest="api_url", required=True,
                        help="Azure Load Balancer URL, e.g. http://<LB_PUBLIC_IP>")
    parser.add_argument("--concurrency", type=int, default=16, help="Number of concurrent worker threads")
    parser.add_argument("--duration", type=float, default=0.0,
                        help="Run for this many seconds (overrides --requests when > 0)")
    parser.add_argument("--requests", type=int, default=200, help="Total requests to send when --duration is 0")
    parser.add_argument("--dataset", default="data/processed/test_queries.json")
    parser.add_argument("--report-every", type=float, default=15.0, help="Progress print interval in seconds")
    args = parser.parse_args()

    health = get_json(args.api_url, "/health")
    print(f"Connected to {args.api_url} (initial probe instance={health.get('instance_name')}, "
          f"zone={health.get('availability_zone')})")

    queries = [item["query"] for item in load_query_dataset(args.dataset) if item.get("should_cache", True)]
    max_requests = 0 if args.duration > 0 else args.requests
    mode = f"{args.duration:.0f}s" if args.duration > 0 else f"{args.requests} requests"
    print(f"Load: {args.concurrency} concurrent workers for {mode} over {len(queries)} cacheable queries")

    stats = _Stats()
    stop = threading.Event()
    counter = itertools.count()
    threads = [
        threading.Thread(target=_worker, args=(args.api_url, queries, counter, stop, max_requests, stats), daemon=True)
        for _ in range(args.concurrency)
    ]
    t_start = time.perf_counter()
    for t in threads:
        t.start()

    try:
        next_report = args.report_every
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
            elapsed = time.perf_counter() - t_start
            if args.duration > 0 and elapsed >= args.duration:
                stop.set()
            if elapsed >= next_report:
                next_report += args.report_every
                with stats.lock:
                    rps = stats.sent / max(0.01, elapsed)
                    print(f"[t={elapsed:5.0f}s] sent={stats.sent} ok={stats.ok} err={sum(stats.errors.values())} "
                          f"rps={rps:5.1f} hits={stats.hits} instances={dict(stats.instances)} "
                          f"zones={dict(stats.zones)}", flush=True)
    except KeyboardInterrupt:
        print("Interrupted - stopping workers...")
        stop.set()
    for t in threads:
        t.join(timeout=50)

    wall_s = time.perf_counter() - t_start
    print("\n=== Load & Multi-AZ Distribution Summary (Rubric B6 Evidence) ===")
    print(f"Requests sent      : {stats.sent} in {wall_s:.1f}s ({stats.sent / max(0.01, wall_s):.1f} req/s)")
    print(f"Successful         : {stats.ok}   Errors: {dict(stats.errors) or 0}")
    if stats.ok:
        print(f"Semantic Cache Hits: {stats.hits}/{stats.ok} ({stats.hits / stats.ok * 100:.1f}%)")
        print(f"Client Latency     : mean={sum(stats.latencies) / len(stats.latencies):.1f} ms  "
              f"p50={_pct(stats.latencies, 50):.1f} ms  p95={_pct(stats.latencies, 95):.1f} ms")
    print(f"VMSS Instance Split: {dict(stats.instances)}")
    print(f"Availability Zones : {dict(stats.zones)}")


if __name__ == "__main__":
    main()
