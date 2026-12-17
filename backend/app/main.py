"""FastAPI entrypoint with lifespan resource management and Azure Monitor integration."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from backend.app.api.routes import router
from backend.app.cache.base import BaseSemanticCache
from backend.app.cache.in_memory import InMemorySemanticCache
from backend.app.cache.redis_cache import RedisSemanticCache
from backend.app.config import Settings, get_settings
from backend.app.services.llm_service import AzureOpenAIProvider, BaseLLMProvider
from backend.app.services.metrics_store import MetricsStore
from backend.app.services.orchestrator import (
    AzureInstanceIdentity,
    SemanticCacheOrchestrator,
)
from backend.app.services.storage_service import BlobStorageService


def configure_logging_and_telemetry(settings: Settings) -> None:
    """Configure structured logging and optional Azure Monitor Application Insights exporter."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    conn_str = (
        settings.applicationinsights_connection_string.get_secret_value()
        if settings.applicationinsights_connection_string
        else ""
    )
    if conn_str:
        try:
            from azure.monitor.opentelemetry import configure_azure_monitor

            configure_azure_monitor(connection_string=conn_str)
            logging.getLogger(__name__).info("Azure Monitor Application Insights telemetry enabled.")
        except Exception as exc:  # pragma: no cover  # noqa: BLE001
            logging.getLogger(__name__).warning("Azure Monitor OpenTelemetry setup skipped: %s", exc)


def create_app(
    *,
    settings: Settings | None = None,
    cache_override: BaseSemanticCache | None = None,
    llm_override: BaseLLMProvider | None = None,
    storage_override: BlobStorageService | None = None,
    identity_override: AzureInstanceIdentity | None = None,
) -> FastAPI:
    """Application factory enabling clean dependency overrides in automated tests."""
    cfg = settings or get_settings()
    configure_logging_and_telemetry(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cache: BaseSemanticCache
        if cache_override is not None:
            cache = cache_override
        elif cfg.cache_backend == "redis":
            cache = RedisSemanticCache(cfg)
        else:
            cache = InMemorySemanticCache(max_entries=cfg.cache_max_entries)

        llm_provider = llm_override or AzureOpenAIProvider(cfg)
        storage = storage_override or BlobStorageService(cfg)
        metrics_store = MetricsStore(log_path=cfg.local_metrics_log_path)
        orchestrator = SemanticCacheOrchestrator(
            settings=cfg,
            cache=cache,
            llm_provider=llm_provider,
            metrics_store=metrics_store,
            instance_identity=identity_override,
        )

        app.state.settings = cfg
        app.state.cache = cache
        app.state.llm_provider = llm_provider
        app.state.storage = storage
        app.state.metrics_store = metrics_store
        app.state.orchestrator = orchestrator

        yield

        await cache.close()
        await llm_provider.close()
        await storage.close()

    application = FastAPI(
        title="CS489 Semantic Caching for Cloud-Hosted LLM (Microsoft Azure)",
        description=(
            "Reduces latency, token consumption, and API cost of Azure OpenAI requests via "
            "scoped semantic vector caching with safety guardrails and direct Blob telemetry."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    application.include_router(router)
    return application


app = create_app()
