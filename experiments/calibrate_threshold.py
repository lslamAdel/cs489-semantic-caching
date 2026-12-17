"""Validation-set similarity threshold calibration (avoids tuning on the held-out test set).

Methodology (following vCache, Schroeder et al. 2025):
1. Loads ONLY `data/processed/validation_queries.json` (disjoint from `test_queries.json`).
2. Generates embeddings using the exact configured embedding model (`text-embedding-3-small`).
3. Simulates exact sequential online cache admission, safety guardrails, and cosine lookup
   for every candidate threshold tau in [--min-tau, --max-tau] (default 0.40-0.99, step 0.01).
4. Selects tau* that maximizes valid semantic cache hit rate subject to
   `incorrect_cache_hit_rate <= max_incorrect_hit_rate` (default 5.0%).
5. Writes `experiments/results/calibration_report.json` for use by `semantic_cache.py`
   and `evaluation.py`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from backend.app.cache.base import cosine_similarity, normalize_vector
from backend.app.config import Settings, get_settings
from backend.app.services.guardrails import evaluate_cache_eligibility
from backend.app.services.llm_service import AzureOpenAIProvider, BaseLLMProvider
from experiments.http_client import load_query_dataset


async def calibrate_on_validation(
    validation_queries: list[dict[str, Any]],
    *,
    llm_provider: BaseLLMProvider,
    settings: Settings,
    max_incorrect_hit_rate: float = 0.05,
    min_tau: float = 0.40,
    max_tau: float = 0.99,
    step: float = 0.01,
) -> dict[str, Any]:
    """Embed validation queries once and evaluate sequential online cache behavior across tau grid."""
    prepared: list[dict[str, Any]] = []
    for item in validation_queries:
        q_text = str(item["query"])
        decision = evaluate_cache_eligibility(
            q_text,
            enable_time_sensitive_bypass=settings.enable_time_sensitive_bypass,
            enable_pii_bypass=settings.enable_pii_bypass,
        )
        emb_vec: list[float] | None = None
        if decision.allow_cache:
            emb_res = await llm_provider.generate_embedding(q_text)
            emb_vec = normalize_vector(emb_res.embedding)
        prepared.append(
            {
                **item,
                "allow_cache": decision.allow_cache,
                "bypass_reason": decision.bypass_reason,
                "norm_embedding": emb_vec,
            }
        )

    thresholds: list[float] = []
    curr = min_tau
    while curr <= max_tau + 1e-9:
        thresholds.append(round(curr, 3))
        curr += step

    sweep_results: list[dict[str, Any]] = []
    total_q = len(prepared)

    for tau in thresholds:
        # Sequential online cache state: list of (norm_embedding, intent_id, query_text)
        online_cache: list[tuple[list[float], str, str]] = []
        total_hits = 0
        correct_hits = 0
        incorrect_hits = 0
        bypassed = 0

        for item in prepared:
            if not item["allow_cache"] or item["norm_embedding"] is None:
                bypassed += 1
                continue

            q_vec = item["norm_embedding"]
            best_sim = -1.0
            best_intent = ""
            for cached_vec, cached_intent, _cached_q in online_cache:
                sim = cosine_similarity(q_vec, cached_vec, already_normalized=True)
                if sim > best_sim:
                    best_sim = sim
                    best_intent = cached_intent

            if online_cache and best_sim >= tau:
                total_hits += 1
                if bool(item.get("should_cache", True)) and best_intent == item["intent_id"]:
                    correct_hits += 1
                else:
                    incorrect_hits += 1
            else:
                # Cache miss -> admit new response into online validation cache
                online_cache.append((q_vec, str(item["intent_id"]), str(item["query"])))

        hit_rate = total_hits / total_q if total_q else 0.0
        valid_hit_rate = correct_hits / total_q if total_q else 0.0
        incorrect_hit_rate = (incorrect_hits / total_hits) if total_hits > 0 else 0.0

        sweep_results.append(
            {
                "threshold": tau,
                "total_queries": total_q,
                "total_hits": total_hits,
                "correct_hits": correct_hits,
                "incorrect_hits": incorrect_hits,
                "bypassed": bypassed,
                "hit_rate": round(hit_rate, 4),
                "valid_hit_rate": round(valid_hit_rate, 4),
                "incorrect_cache_hit_rate": round(incorrect_hit_rate, 4),
                "meets_error_bound": incorrect_hit_rate <= max_incorrect_hit_rate,
            }
        )

    feasible = [row for row in sweep_results if row["meets_error_bound"] and row["total_hits"] > 0]
    if feasible:
        # Maximize valid_hit_rate; break ties toward higher (more conservative) threshold
        best_row = max(feasible, key=lambda r: (r["valid_hit_rate"], -r["incorrect_cache_hit_rate"], r["threshold"]))
    else:
        best_row = min(sweep_results, key=lambda r: (r["incorrect_cache_hit_rate"], -r["threshold"]))

    return {
        "selected_threshold": best_row["threshold"],
        "max_incorrect_hit_rate_target": max_incorrect_hit_rate,
        "validation_query_count": total_q,
        "embedding_deployment": settings.azure_openai_embedding_deployment,
        "selected_metrics": best_row,
        "sweep": sweep_results,
    }


async def _async_main(args: argparse.Namespace) -> None:
    settings = get_settings()
    val_queries = load_query_dataset(args.dataset, from_blob=args.from_blob)
    provider = AzureOpenAIProvider(settings)
    try:
        report = await calibrate_on_validation(
            val_queries,
            llm_provider=provider,
            settings=settings,
            max_incorrect_hit_rate=args.max_error_rate,
            min_tau=args.min_tau,
            max_tau=args.max_tau,
        )
    finally:
        await provider.close()

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for row in report["sweep"]:
        print(
            f"  tau={row['threshold']:.2f}  hit={row['hit_rate']*100:5.1f}%  "
            f"incorrect={row['incorrect_cache_hit_rate']*100:5.2f}%"
        )
    sel = report["selected_metrics"]
    if not sel.get("meets_error_bound", True):
        print(
            f"[WARNING] No threshold in [{args.min_tau:.2f}, {args.max_tau:.2f}] keeps incorrect hits <= "
            f"{args.max_error_rate * 100:.1f}%. The value below is only the least-bad one - report this, "
            "or widen --max-tau / relax --max-error-rate."
        )
    print(
        f"[Calibration Complete] Selected tau* = {report['selected_threshold']:.2f} "
        f"(val hit_rate={sel['hit_rate']*100:.1f}%, incorrect_hit_rate={sel['incorrect_cache_hit_rate']*100:.2f}%) "
        f"-> {out_path}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate semantic similarity threshold tau* on validation split.")
    parser.add_argument("--dataset", default="data/processed/validation_queries.json")
    parser.add_argument("--output", default="experiments/results/calibration_report.json")
    parser.add_argument("--max-error-rate", type=float, default=0.05, help="Max allowed incorrect cache-hit rate (default: 0.05)")
    parser.add_argument("--from-blob", action="store_true", help="Read validation_queries.json directly from Azure Blob Storage.")
    parser.add_argument("--min-tau", type=float, default=0.40, help="Lowest threshold in the sweep (default: 0.40)")
    parser.add_argument("--max-tau", type=float, default=0.99, help="Highest threshold in the sweep (default: 0.99)")
    args = parser.parse_args()
    asyncio.run(_async_main(args))


if __name__ == "__main__":
    main()
