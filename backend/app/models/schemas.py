"""Pydantic schemas for API requests, responses, cache entries, and telemetry."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class QueryRequest(BaseModel):
    """Incoming user or benchmark LLM query request."""

    query: str = Field(..., min_length=2, max_length=4000, description="User natural-language prompt")
    mode: Literal["semantic_cache", "baseline"] = Field(
        default="semantic_cache",
        description="'baseline' forces direct LLM call (Approach A); 'semantic_cache' runs Approach B.",
    )
    tenant_id: str = Field(
        default="public",
        min_length=1,
        max_length=128,
        pattern=r"^[a-zA-Z0-9_\-\.]+$",
        description="Tenant or user scope identifier to prevent cross-tenant cache leakage.",
    )
    scope: Literal["shared", "user_private"] = Field(
        default="shared",
        description="'shared' scopes within tenant_id; 'user_private' isolates strictly to user_id.",
    )
    user_id: str | None = Field(
        default=None,
        max_length=128,
        pattern=r"^[a-zA-Z0-9_\-\.]*$",
        description="Required when scope='user_private'.",
    )
    similarity_threshold: float | None = Field(
        default=None,
        ge=0.50,
        le=0.999,
        description="Optional per-request override of similarity threshold tau (useful for calibration).",
    )
    ttl_seconds: int | None = Field(
        default=None,
        ge=10,
        le=604800,
        description="Optional TTL override in seconds for newly stored cache entry.",
    )
    bypass_cache: bool = Field(
        default=False,
        description="Explicit client flag to skip reading/writing the semantic cache.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Non-sensitive audit tags (e.g., benchmark query_id or ground-truth intent_id). Never used in lookup.",
    )

    @field_validator("query")
    @classmethod
    def validate_non_blank_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Query must contain at least 2 non-whitespace characters.")
        return cleaned


class LatencyBreakdownMs(BaseModel):
    """Fine-grained wall-clock latency breakdown in milliseconds."""

    guardrail_ms: float = 0.0
    embedding_ms: float = 0.0
    cache_lookup_ms: float = 0.0
    llm_ms: float = 0.0
    cache_write_ms: float = 0.0
    total_ms: float = 0.0


class TokenUsage(BaseModel):
    """Measured token counts returned by Azure OpenAI."""

    embedding_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_llm_tokens: int = 0


class CostBreakdownUsd(BaseModel):
    """Calculated USD cost estimate derived from measured tokens and verified retail rates."""

    embedding_cost_usd: float = 0.0
    llm_input_cost_usd: float = 0.0
    llm_output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0
    estimated_avoided_llm_cost_usd: float = 0.0


class QueryResponse(BaseModel):
    """Structured response returned by POST /api/v1/query."""

    request_id: str
    mode: Literal["semantic_cache", "baseline"]
    response_text: str
    source: Literal["llm", "semantic_cache"]
    cache_hit: bool
    cache_bypassed: bool = False
    bypass_reason: str | None = None
    similarity_score: float | None = None
    threshold_used: float | None = None
    matched_entry_id: str | None = None
    matched_query: str | None = None
    matched_metadata: dict[str, Any] | None = None
    model_deployment: str
    embedding_deployment: str | None = None
    prompt_version: str
    scope_key: str | None = None
    latency_ms: LatencyBreakdownMs
    tokens: TokenUsage
    cost_usd: CostBreakdownUsd
    served_by_instance: str
    availability_zone: str
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CacheEntry(BaseModel):
    """Canonical representation of an item stored in the semantic cache."""

    entry_id: str
    scope_key: str
    tenant_id: str
    model_deployment: str
    embedding_deployment: str
    prompt_version: str
    query_text: str
    response_text: str
    embedding: list[float]
    prompt_tokens_saved_estimate: int = 0
    completion_tokens_saved_estimate: int = 0
    created_at_epoch: float
    expires_at_epoch: float
    hit_count: int = 0
    last_hit_epoch: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class CacheSearchMatch(BaseModel):
    """Nearest-neighbor match returned by a semantic cache backend."""

    entry: CacheEntry
    similarity_score: float


class CacheInvalidateRequest(BaseModel):
    """Request payload to invalidate cache entries by tenant/scope or flush all."""

    tenant_id: str | None = Field(default=None, description="Invalidate only entries for this tenant_id.")
    prompt_version: str | None = Field(default=None, description="Invalidate entries for a specific prompt version.")
    flush_all: bool = Field(default=False, description="Set true to clear the entire semantic cache.")


class MetricsSummaryResponse(BaseModel):
    """Aggregated runtime telemetry across Baseline and Semantic Cache modes."""

    total_requests: int
    baseline_requests: int
    semantic_cache_requests: int
    cache_hits: int
    cache_misses: int
    cache_bypassed: int
    cache_hit_rate: float
    avoided_llm_calls: int
    avoided_llm_pct: float
    mean_latency_ms: float
    p50_latency_ms: float
    p95_latency_ms: float
    hit_mean_latency_ms: float
    miss_mean_latency_ms: float
    total_embedding_tokens: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cost_usd: float
    estimated_avoided_cost_usd: float
    active_cache_entries: int
    cache_backend: str


class HealthResponse(BaseModel):
    """Health & Azure instance metadata probe response (used by Azure Load Balancer)."""

    status: Literal["healthy", "degraded"]
    app_name: str
    app_env: str
    cache_backend: str
    cache_healthy: bool
    active_cache_entries: int
    azure_openai_configured: bool
    auth_mode: str
    blob_storage_configured: bool
    instance_name: str
    availability_zone: str
    vm_size: str
    timestamp_utc: datetime = Field(default_factory=lambda: datetime.now(UTC))
