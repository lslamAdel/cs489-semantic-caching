"""Approach A — Baseline experiment runner (every query sent directly to Azure OpenAI)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from experiments.http_client import (
    load_query_dataset,
    post_query_with_retry,
    write_jsonl,
)


def _ident(item: dict[str, Any]) -> dict[str, Any]:
    return {k: item.get(k) for k in ("query_id", "query", "intent_id", "category", "source")}


def run_baseline_experiment(
    *,
    api_url: str,
    queries: list[dict[str, Any]],
    output_path: Path,
    skipped: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Execute every test query in `mode='baseline'` against the live service endpoint.

    Queries the service cannot answer (e.g. refused by the Azure OpenAI content filter) are not recorded;
    they are appended to `skipped` (if given) so the caller can exclude them from every approach.
    """
    records: list[dict[str, Any]] = []
    total = len(queries)

    for idx, item in enumerate(queries, start=1):
        resp, err = post_query_with_retry(
            api_url,
            {
                "query": item["query"],
                "mode": "baseline",
                "tenant_id": item.get("tenant_id", "cs489_eval"),
                "metadata": {
                    "query_id": item["query_id"],
                    "intent_id": item["intent_id"],
                    "category": item["category"],
                },
            },
        )
        if resp is None:
            print(f"[Baseline {idx:3d}/{total}] {item['query_id']} SKIPPED - {err[:120]}")
            if skipped is not None:
                skipped.append({**_ident(item), "phase": "baseline", "error": err})
            continue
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
            print(f"[Baseline {idx:3d}/{total}] {item['query_id']} ({item['category']}) -> {lat:.1f} ms")

    write_jsonl(output_path, records)
    print(f"Saved {len(records)} baseline records -> {output_path}")
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Approach A (Direct LLM Baseline) benchmark.")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="Base URL of deployed FastAPI service")
    parser.add_argument("--dataset", default="data/processed/test_queries.json")
    parser.add_argument("--output", default="experiments/results/baseline_results.jsonl")
    parser.add_argument("--from-blob", action="store_true", help="Load test_queries.json directly from Azure Blob Storage")
    args = parser.parse_args()

    queries = load_query_dataset(args.dataset, from_blob=args.from_blob)
    run_baseline_experiment(api_url=args.api_url, queries=queries, output_path=Path(args.output))


if __name__ == "__main__":
    main()
