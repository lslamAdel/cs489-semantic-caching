"""FastAPI routes for semantic-cached LLM queries, telemetry, cache admin, and Blob sync."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from backend.app.models.schemas import (
    CacheInvalidateRequest,
    HealthResponse,
    MetricsSummaryResponse,
    QueryRequest,
    QueryResponse,
)

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health_probe(request: Request) -> HealthResponse:
    """Azure Load Balancer health probe & VMSS Availability Zone identity endpoint."""
    state = request.app.state
    cache_ok = await state.cache.health_check()
    active_entries = await state.cache.count() if cache_ok else 0
    identity = state.orchestrator.identity

    return HealthResponse(
        status="healthy" if cache_ok else "degraded",
        app_name=state.settings.app_name,
        app_env=state.settings.app_env,
        cache_backend=state.cache.backend_name,
        cache_healthy=cache_ok,
        active_cache_entries=active_entries,
        azure_openai_configured=bool(state.settings.azure_openai_endpoint),
        auth_mode=state.llm_provider.auth_mode,
        blob_storage_configured=state.storage.is_configured,
        instance_name=identity.instance_name,
        availability_zone=identity.availability_zone,
        vm_size=identity.vm_size,
    )


@router.post("/api/v1/query", response_model=QueryResponse, tags=["inference"])
async def execute_query(payload: QueryRequest, request: Request) -> QueryResponse:
    """Execute an LLM query in either 'semantic_cache' (Approach B) or 'baseline' (Approach A) mode."""
    state = request.app.state
    try:
        return await state.orchestrator.handle_query(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Upstream inference or cache operation failed: {type(exc).__name__}",
        ) from exc


@router.get("/api/v1/metrics", response_model=MetricsSummaryResponse, tags=["observability"])
async def get_metrics(request: Request) -> MetricsSummaryResponse:
    """Return aggregated latency (Mean/P50/P95), hit rate, avoided calls, token, and USD cost metrics."""
    state = request.app.state
    active_entries = await state.cache.count()
    return await state.metrics_store.summarize(
        active_cache_entries=active_entries,
        cache_backend=state.cache.backend_name,
    )


@router.post("/api/v1/metrics/flush-to-blob", tags=["observability"])
async def flush_metrics_to_blob(request: Request) -> dict[str, Any]:
    """Upload accumulated telemetry records directly to Azure Blob Storage `results/` container (Rubric B3)."""
    state = request.app.state
    if not state.storage.is_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AZURE_STORAGE_ACCOUNT_URL is not configured.",
        )
    records = await state.metrics_store.export_records()
    summary = await state.metrics_store.summarize(
        active_cache_entries=await state.cache.count(),
        cache_backend=state.cache.backend_name,
    )
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    inst = state.orchestrator.identity.instance_name
    blob_name = f"telemetry/{ts}_{inst}_metrics.json"
    blob_url = await state.storage.upload_json(
        container_name=state.settings.azure_storage_container_results,
        blob_name=blob_name,
        payload={"summary": summary.model_dump(), "records": records},
    )
    return {"uploaded": True, "record_count": len(records), "blob_name": blob_name, "blob_url": blob_url}


@router.post("/api/v1/metrics/reset", tags=["observability"])
async def reset_metrics(request: Request) -> dict[str, str]:
    """Reset runtime telemetry counters between isolated benchmark runs."""
    await request.app.state.metrics_store.reset()
    return {"status": "reset"}


@router.post("/api/v1/cache/invalidate", tags=["cache-admin"])
async def invalidate_cache(payload: CacheInvalidateRequest, request: Request) -> dict[str, Any]:
    """Invalidate semantic cache entries by tenant_id, prompt_version, or flush_all."""
    if not payload.flush_all and payload.tenant_id is None and payload.prompt_version is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Specify tenant_id, prompt_version, or set flush_all=true.",
        )
    deleted = await request.app.state.cache.invalidate(
        tenant_id=payload.tenant_id,
        prompt_version=payload.prompt_version,
        flush_all=payload.flush_all,
    )
    return {"deleted_entries": deleted}
