"""Approach B — Proposed Semantic Caching experiment runner."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from experiments.baseline import _ident
from experiments.http_client import (
    load_query_dataset,
    post_json,
    post_query_with_retry,
    write_jsonl,
)


def run_semantic_cache_experiment(
    *,
    api_url: str,
    queries: list[dict[str, Any]],
    threshold: float,
    output_path: Path,
    flush_before_run: bool = True,
    skipped: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Flush cache for clean cold-start reproducibility, then run `mode='semantic_cache'`."""
    if flush_before_run:
        flush_res = post_json(api_url, "/api/v1/cache/invalidate", {"flush_all": True})
        print(f"[Semantic Cache] Flushed cache before benchmark (deleted={flush_res.get('deleted_entries', 0)})")

    records: list[dict[str, Any]] = []
    total = len(queries)
    hits_so_far = 0

    for idx, item in enumerate(queries, start=1):
        resp, err = post_query_with_retry(
            api_url,
            {
                "query": item["query"],
                "mode": "semantic_cache",
                "tenant_id": item.get("tenant_id", "cs489_eval"),
                "similarity_threshold": threshold,
                "metadata": {
                    "query_id": item["query_id"],
                    "intent_id": item["intent_id"],
                    "category": item["category"],
                },
            },
        )
        if resp is None:
            print(f"[Semantic {idx:3d}/{total}] {item['query_id']} SKIPPED - {err[:120]}")
            if skipped is not None:
                skipped.append({**_ident(item), "phase": "semantic_cache", "error": err})
            continue
        if resp.get("cache_hit"):
            hits_so_far += 1
        merged = {
            "query_id": item["query_id"],
            "query": item["query"],
            "intent_id": item["intent_id"],
            "category": item["category"],
            "expected_outcome": item["expected_outcome"],
            "should_cache": item.get("should_cache", True),
            "source": item.get("source"),
            "api_response": resp,
        }
        records.append(merged)
        if idx % 10 == 0 or idx == total:
            lat = resp["latency_ms"]["total_ms"]
            tag = "HIT" if resp["cache_hit"] else ("BYPASS" if resp["cache_bypassed"] else "MISS")
            print(
                f"[Semantic {idx:3d}/{total}] {item['query_id']} ({tag}, hit_rate={hits_so_far/idx*100:.1f}%) -> {lat:.1f} ms"
            )

    write_jsonl(output_path, records)
    print(f"Saved {len(records)} semantic-cache records -> {output_path}")
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Approach B (Proposed Semantic Caching) benchmark.")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="Base URL of deployed FastAPI service")
    parser.add_argument("--dataset", default="data/processed/test_queries.json")
    parser.add_argument("--threshold", type=float, default=0.86, help="Calibrated cosine similarity threshold tau*")
    parser.add_argument("--output", default="experiments/results/semantic_cache_results.jsonl")
    parser.add_argument("--no-flush", action="store_true", help="Do not flush cache prior to run")
    parser.add_argument("--from-blob", action="store_true", help="Load test_queries.json directly from Azure Blob Storage")
    args = parser.parse_args()

    queries = load_query_dataset(args.dataset, from_blob=args.from_blob)
    run_semantic_cache_experiment(
        api_url=args.api_url,
        queries=queries,
        threshold=args.threshold,
        output_path=Path(args.output),
        flush_before_run=not args.no_flush,
    )


if __name__ == "__main__":
    main()
