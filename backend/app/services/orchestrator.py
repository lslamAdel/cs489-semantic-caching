"""End-to-end request orchestrator for Approach A (Baseline) & Approach B (Semantic Cache)."""

from __future__ import annotations

import json
import logging
import socket
import time
import urllib.request
import uuid
from dataclasses import dataclass

from backend.app.cache.base import BaseSemanticCache, build_scope_key
from backend.app.config import Settings
from backend.app.models.schemas import (
    CacheEntry,
    LatencyBreakdownMs,
    QueryRequest,
    QueryResponse,
    TokenUsage,
)
from backend.app.services.cost_calculator import CostCalculator
from backend.app.services.guardrails import (
    evaluate_cache_eligibility,
    redact_sensitive_for_logs,
)
from backend.app.services.llm_service import BaseLLMProvider
from backend.app.services.metrics_store import MetricsStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AzureInstanceIdentity:
    """Azure VM / VMSS compute metadata resolved from Azure IMDS (169.254.169.254)."""

    instance_name: str
    availability_zone: str
    vm_size: str


def resolve_azure_instance_identity(timeout_sec: float = 0.25) -> AzureInstanceIdentity:
    """Query Azure IMDS on Azure VMs/VMSS; fall back cleanly to local hostname off-Azure."""
    imds_url = "http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01"
    req = urllib.request.Request(imds_url, headers={"Metadata": "true"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return AzureInstanceIdentity(
                instance_name=str(payload.get("name") or socket.gethostname()),
                availability_zone=str(payload.get("zone") or "regional-unpinned"),
                vm_size=str(payload.get("vmSize") or "azure-compute"),
            )
    except (OSError, ValueError):
        return AzureInstanceIdentity(
            instance_name=socket.gethostname(),
            availability_zone="local-dev",
            vm_size="local",
        )


class SemanticCacheOrchestrator:
    """Executes Baseline (Approach A) and Semantic Cache (Approach B) pipelines."""

    def __init__(
        self,
        *,
        settings: Settings,
        cache: BaseSemanticCache,
        llm_provider: BaseLLMProvider,
        metrics_store: MetricsStore,
        instance_identity: AzureInstanceIdentity | None = None,
    ) -> None:
        self._settings = settings
        self._cache = cache
        self._llm = llm_provider
        self._metrics = metrics_store
        self._cost = CostCalculator(settings)
        self._identity = instance_identity or resolve_azure_instance_identity()

    @property
    def identity(self) -> AzureInstanceIdentity:
        return self._identity

    async def handle_query(self, req: QueryRequest) -> QueryResponse:
        """Process a single query through Baseline or Semantic Cache pipeline."""
        req_start = time.perf_counter()
        request_id = uuid.uuid4().hex
        threshold = (
            req.similarity_threshold
            if req.similarity_threshold is not None
            else self._settings.similarity_threshold
        )
        ttl_seconds = (
            req.ttl_seconds
            if req.ttl_seconds is not None
            else self._settings.cache_ttl_seconds
        )

        # Approach A — Baseline: send directly to LLM without embedding or cache
        if req.mode == "baseline":
            completion = await self._llm.generate_completion(req.query)
            total_ms = (time.perf_counter() - req_start) * 1000.0
            tokens = TokenUsage(
                embedding_tokens=0,
                prompt_tokens=completion.prompt_tokens,
                completion_tokens=completion.completion_tokens,
                total_llm_tokens=completion.prompt_tokens + completion.completion_tokens,
            )
            cost = self._cost.compute_query_cost(tokens, cache_hit=False)
            response = QueryResponse(
                request_id=request_id,
                mode="baseline",
                response_text=completion.response_text,
                source="llm",
                cache_hit=False,
                cache_bypassed=False,
                model_deployment=self._settings.azure_openai_chat_deployment,
                embedding_deployment=None,
                prompt_version=self._settings.prompt_version,
                latency_ms=LatencyBreakdownMs(
                    llm_ms=completion.latency_ms,
                    total_ms=round(total_ms, 3),
                ),
                tokens=tokens,
                cost_usd=cost,
                served_by_instance=self._identity.instance_name,
                availability_zone=self._identity.availability_zone,
            )
            await self._metrics.record(req.query, response)
            return response

        # Approach B — Semantic Caching Pipeline
        # Step 1: Safety guardrails & tenant/scope validation
        g0 = time.perf_counter()
        scope_key = build_scope_key(
            tenant_id=req.tenant_id,
            scope=req.scope,
            user_id=req.user_id,
            model_deployment=self._settings.azure_openai_chat_deployment,
            embedding_deployment=self._settings.azure_openai_embedding_deployment,
            prompt_version=self._settings.prompt_version,
            system_prompt=self._settings.llm_system_prompt,
        )
        decision = evaluate_cache_eligibility(
            req.query,
            explicit_bypass=req.bypass_cache,
            enable_time_sensitive_bypass=self._settings.enable_time_sensitive_bypass,
            enable_pii_bypass=self._settings.enable_pii_bypass,
        )
        guardrail_ms = (time.perf_counter() - g0) * 1000.0

        if not decision.allow_cache:
            # Non-cacheable query: forward directly to LLM and do NOT pollute cache
            completion = await self._llm.generate_completion(req.query)
            total_ms = (time.perf_counter() - req_start) * 1000.0
            tokens = TokenUsage(
                embedding_tokens=0,
                prompt_tokens=completion.prompt_tokens,
                completion_tokens=completion.completion_tokens,
                total_llm_tokens=completion.prompt_tokens + completion.completion_tokens,
            )
            cost = self._cost.compute_query_cost(tokens, cache_hit=False)
            response = QueryResponse(
                request_id=request_id,
                mode="semantic_cache",
                response_text=completion.response_text,
                source="llm",
                cache_hit=False,
                cache_bypassed=True,
                bypass_reason=decision.bypass_reason,
                threshold_used=threshold,
                model_deployment=self._settings.azure_openai_chat_deployment,
                embedding_deployment=self._settings.azure_openai_embedding_deployment,
                prompt_version=self._settings.prompt_version,
                scope_key=scope_key,
                latency_ms=LatencyBreakdownMs(
                    guardrail_ms=round(guardrail_ms, 3),
                    llm_ms=completion.latency_ms,
                    total_ms=round(total_ms, 3),
                ),
                tokens=tokens,
                cost_usd=cost,
                served_by_instance=self._identity.instance_name,
                availability_zone=self._identity.availability_zone,
            )
            logger.info(
                "Cache bypassed (reason=%s, req=%s, preview='%s')",
                decision.bypass_reason,
                request_id[:8],
                redact_sensitive_for_logs(req.query, 80),
            )
            await self._metrics.record(req.query, response)
            return response

        # Step 2: Generate semantic embedding for user query
        emb_res = await self._llm.generate_embedding(req.query)

        # Step 3 & 4: Search semantic cache within isolated scope_key & compare against threshold
        c0 = time.perf_counter()
        match, top_sim = await self._cache.search(
            scope_key=scope_key,
            query_embedding=emb_res.embedding,
            threshold=threshold,
        )
        lookup_ms = (time.perf_counter() - c0) * 1000.0

        # Step 5: Cache HIT -> return cached response immediately
        if match is not None:
            total_ms = (time.perf_counter() - req_start) * 1000.0
            tokens = TokenUsage(
                embedding_tokens=emb_res.embedding_tokens,
                prompt_tokens=0,
                completion_tokens=0,
                total_llm_tokens=0,
            )
            cost = self._cost.compute_query_cost(
                tokens,
                cache_hit=True,
                avoided_prompt_tokens=match.entry.prompt_tokens_saved_estimate,
                avoided_completion_tokens=match.entry.completion_tokens_saved_estimate,
            )
            response = QueryResponse(
                request_id=request_id,
                mode="semantic_cache",
                response_text=match.entry.response_text,
                source="semantic_cache",
                cache_hit=True,
                cache_bypassed=False,
                similarity_score=round(match.similarity_score, 6),
                threshold_used=threshold,
                matched_entry_id=match.entry.entry_id,
                matched_query=match.entry.query_text,
                matched_metadata=match.entry.metadata,
                model_deployment=self._settings.azure_openai_chat_deployment,
                embedding_deployment=self._settings.azure_openai_embedding_deployment,
                prompt_version=self._settings.prompt_version,
                scope_key=scope_key,
                latency_ms=LatencyBreakdownMs(
                    guardrail_ms=round(guardrail_ms, 3),
                    embedding_ms=emb_res.latency_ms,
                    cache_lookup_ms=round(lookup_ms, 3),
                    total_ms=round(total_ms, 3),
                ),
                tokens=tokens,
                cost_usd=cost,
                served_by_instance=self._identity.instance_name,
                availability_zone=self._identity.availability_zone,
            )
            logger.info(
                "Semantic HIT (sim=%.4f >= %.2f, entry=%s, total_ms=%.1f)",
                match.similarity_score,
                threshold,
                match.entry.entry_id[:8],
                total_ms,
            )
            await self._metrics.record(req.query, response)
            return response

        # Step 6: Cache MISS -> invoke cloud-hosted LLM
        completion = await self._llm.generate_completion(req.query)

        # Step 7: Store query, normalized embedding, response, and metadata in cache
        w0 = time.perf_counter()
        now_epoch = time.time()
        new_entry = CacheEntry(
            entry_id=uuid.uuid4().hex,
            scope_key=scope_key,
            tenant_id=req.tenant_id,
            model_deployment=self._settings.azure_openai_chat_deployment,
            embedding_deployment=self._settings.azure_openai_embedding_deployment,
            prompt_version=self._settings.prompt_version,
            query_text=req.query,
            response_text=completion.response_text,
            embedding=emb_res.embedding,
            prompt_tokens_saved_estimate=completion.prompt_tokens,
            completion_tokens_saved_estimate=completion.completion_tokens,
            created_at_epoch=now_epoch,
            expires_at_epoch=now_epoch + ttl_seconds,
            hit_count=0,
            last_hit_epoch=0.0,
            metadata=req.metadata,
        )
        await self._cache.store(new_entry)
        write_ms = (time.perf_counter() - w0) * 1000.0

        total_ms = (time.perf_counter() - req_start) * 1000.0
        tokens = TokenUsage(
            embedding_tokens=emb_res.embedding_tokens,
            prompt_tokens=completion.prompt_tokens,
            completion_tokens=completion.completion_tokens,
            total_llm_tokens=completion.prompt_tokens + completion.completion_tokens,
        )
        cost = self._cost.compute_query_cost(tokens, cache_hit=False)
        response = QueryResponse(
            request_id=request_id,
            mode="semantic_cache",
            response_text=completion.response_text,
            source="llm",
            cache_hit=False,
            cache_bypassed=False,
            similarity_score=round(top_sim, 6) if top_sim is not None else None,
            threshold_used=threshold,
            model_deployment=self._settings.azure_openai_chat_deployment,
            embedding_deployment=self._settings.azure_openai_embedding_deployment,
            prompt_version=self._settings.prompt_version,
            scope_key=scope_key,
            latency_ms=LatencyBreakdownMs(
                guardrail_ms=round(guardrail_ms, 3),
                embedding_ms=emb_res.latency_ms,
                cache_lookup_ms=round(lookup_ms, 3),
                llm_ms=completion.latency_ms,
                cache_write_ms=round(write_ms, 3),
                total_ms=round(total_ms, 3),
            ),
            tokens=tokens,
            cost_usd=cost,
            served_by_instance=self._identity.instance_name,
            availability_zone=self._identity.availability_zone,
        )
        logger.info(
            "Semantic MISS (top_sim=%s < %.2f, stored=%s, total_ms=%.1f)",
            f"{top_sim:.4f}" if top_sim is not None else "empty",
            threshold,
            new_entry.entry_id[:8],
            total_ms,
        )
        await self._metrics.record(req.query, response)
        return response
