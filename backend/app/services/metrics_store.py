"""Runtime metrics aggregation and redacted JSONL audit logging."""

from __future__ import annotations

import asyncio
import json
import logging
import math
from pathlib import Path
from typing import Any

from backend.app.models.schemas import MetricsSummaryResponse, QueryResponse
from backend.app.services.guardrails import redact_sensitive_for_logs

logger = logging.getLogger(__name__)


def compute_percentile(sorted_values: list[float], percentile: float) -> float:
    """Compute linear-interpolated percentile (0..100) over pre-sorted floats."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (percentile / 100.0) * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


class MetricsStore:
    """Coroutine-safe telemetry collector for Baseline and Semantic Cache requests."""

    def __init__(self, log_path: str = "logs/query_metrics.jsonl") -> None:
        self._log_path = Path(log_path)
        self._lock = asyncio.Lock()
        self._records: list[dict[str, Any]] = []

    async def record(self, query_text: str, response: QueryResponse) -> None:
        """Record a completed request and append a redacted JSONL audit entry."""
        safe_record = {
            "request_id": response.request_id,
            "timestamp_utc": response.timestamp_utc.isoformat(),
            "mode": response.mode,
            "source": response.source,
            "cache_hit": response.cache_hit,
            "cache_bypassed": response.cache_bypassed,
            "bypass_reason": response.bypass_reason,
            "similarity_score": response.similarity_score,
            "threshold_used": response.threshold_used,
            "matched_entry_id": response.matched_entry_id,
            "model_deployment": response.model_deployment,
            "embedding_deployment": response.embedding_deployment,
            "prompt_version": response.prompt_version,
            "latency_ms": response.latency_ms.model_dump(),
            "tokens": response.tokens.model_dump(),
            "cost_usd": response.cost_usd.model_dump(),
            "served_by_instance": response.served_by_instance,
            "availability_zone": response.availability_zone,
            "redacted_query_preview": redact_sensitive_for_logs(query_text, max_len=160),
        }

        async with self._lock:
            self._records.append(safe_record)
            try:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)
                with self._log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(safe_record, ensure_ascii=False) + "\n")
            except OSError as exc:
                logger.warning("Could not write local metrics JSONL '%s': %s", self._log_path, exc)

    async def summarize(self, *, active_cache_entries: int, cache_backend: str) -> MetricsSummaryResponse:
        """Compute summary metrics across recorded requests."""
        async with self._lock:
            snapshot = list(self._records)

        total = len(snapshot)
        baseline_reqs = sum(1 for r in snapshot if r["mode"] == "baseline")
        sem_reqs = sum(1 for r in snapshot if r["mode"] == "semantic_cache")
        hits = sum(1 for r in snapshot if r["mode"] == "semantic_cache" and r["cache_hit"])
        bypassed = sum(1 for r in snapshot if r["mode"] == "semantic_cache" and r["cache_bypassed"])
        misses = sem_reqs - hits

        all_latencies = sorted(float(r["latency_ms"]["total_ms"]) for r in snapshot)
        hit_latencies = [float(r["latency_ms"]["total_ms"]) for r in snapshot if r["cache_hit"]]
        miss_latencies = [float(r["latency_ms"]["total_ms"]) for r in snapshot if not r["cache_hit"]]

        emb_tokens = sum(int(r["tokens"]["embedding_tokens"]) for r in snapshot)
        prompt_tokens = sum(int(r["tokens"]["prompt_tokens"]) for r in snapshot)
        comp_tokens = sum(int(r["tokens"]["completion_tokens"]) for r in snapshot)
        total_cost = sum(float(r["cost_usd"]["total_cost_usd"]) for r in snapshot)
        avoided_cost = sum(float(r["cost_usd"]["estimated_avoided_llm_cost_usd"]) for r in snapshot)

        hit_rate = (hits / sem_reqs) if sem_reqs > 0 else 0.0
        avoided_pct = (hits / sem_reqs * 100.0) if sem_reqs > 0 else 0.0

        return MetricsSummaryResponse(
            total_requests=total,
            baseline_requests=baseline_reqs,
            semantic_cache_requests=sem_reqs,
            cache_hits=hits,
            cache_misses=misses,
            cache_bypassed=bypassed,
            cache_hit_rate=round(hit_rate, 4),
            avoided_llm_calls=hits,
            avoided_llm_pct=round(avoided_pct, 2),
            mean_latency_ms=round(sum(all_latencies) / len(all_latencies), 3) if all_latencies else 0.0,
            p50_latency_ms=round(compute_percentile(all_latencies, 50.0), 3),
            p95_latency_ms=round(compute_percentile(all_latencies, 95.0), 3),
            hit_mean_latency_ms=round(sum(hit_latencies) / len(hit_latencies), 3) if hit_latencies else 0.0,
            miss_mean_latency_ms=round(sum(miss_latencies) / len(miss_latencies), 3) if miss_latencies else 0.0,
            total_embedding_tokens=emb_tokens,
            total_prompt_tokens=prompt_tokens,
            total_completion_tokens=comp_tokens,
            total_cost_usd=round(total_cost, 8),
            estimated_avoided_cost_usd=round(avoided_cost, 8),
            active_cache_entries=active_cache_entries,
            cache_backend=cache_backend,
        )

    async def export_records(self) -> list[dict[str, Any]]:
        """Return copy of all recorded telemetry dictionaries."""
        async with self._lock:
            return list(self._records)

    async def reset(self) -> None:
        """Clear in-memory telemetry counters (useful between isolated benchmark runs)."""
        async with self._lock:
            self._records.clear()
