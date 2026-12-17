"""Centralized, validated configuration using Pydantic v2.

Security design:
- No credentials or API keys are hardcoded anywhere in source code.
- On Azure compute (VM / VMSS / Container Apps), leave `AZURE_OPENAI_API_KEY` empty so
  `DefaultAzureCredential` authenticates using the attached Azure Managed Identity.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr


def _load_dotenv_dict(dotenv_path: str = ".env") -> dict[str, str]:
    """Lightweight .env parser used when pydantic-settings is not installed."""
    values: dict[str, str] = {}
    path = Path(dotenv_path)
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key.lower()] = val
    return values


class Settings(BaseModel):
    """Application settings loaded from environment variables or optional local .env file."""

    # Application metadata
    app_name: str = "cs489-azure-semantic-cache"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    log_level: str = "INFO"

    # Azure OpenAI (Microsoft Foundry Models)
    azure_openai_endpoint: str = ""
    azure_openai_api_version: str = "2025-01-01-preview"
    azure_openai_chat_deployment: str = "gpt-4.1-mini"
    azure_openai_embedding_deployment: str = "text-embedding-3-small"
    azure_openai_embedding_dimensions: int = Field(default=1536, ge=64, le=3072)
    azure_openai_api_key: SecretStr | None = None
    azure_client_id: str | None = None

    # Fixed inference parameters (kept identical across Baseline and Semantic Cache)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=300, ge=16, le=4096)
    llm_system_prompt: str = (
        "You are a precise, helpful Cloud Computing and Computer Science technical assistant. "
        "Answer concisely and accurately."
    )
    prompt_version: str = "v1.0"

    # Semantic Cache parameters
    cache_backend: Literal["redis", "memory"] = "memory"
    similarity_threshold: float = Field(default=0.66, ge=0.0, le=1.0)  # first calibration; experiments pass tau* per request
    cache_ttl_seconds: int = Field(default=3600, ge=10, le=604800)
    cache_max_entries: int = Field(default=5000, ge=10, le=500000)
    redis_index_name: str = "idx:semcache:v1"

    # Redis / Azure Managed Redis connection
    redis_url: str = "redis://localhost:6379/0"
    redis_auth_mode: Literal["none", "access_key", "entra"] = "none"
    azure_redis_host: str = ""
    azure_redis_port: int = 10000
    azure_redis_entra_principal_id: str = ""

    # Semantic cache safety guardrails
    enable_time_sensitive_bypass: bool = True
    enable_pii_bypass: bool = True

    # Azure Blob Storage (Rubric B3: raw / processed / results)
    azure_storage_account_url: str = ""
    azure_storage_container_raw: str = "raw"
    azure_storage_container_processed: str = "processed"
    azure_storage_container_results: str = "results"

    # Local metrics log path (mirrored to Azure Blob Storage when configured)
    local_metrics_log_path: str = "logs/query_metrics.jsonl"

    # Azure Monitor / Application Insights (Rubric B7)
    applicationinsights_connection_string: SecretStr | None = None

    # Verified Azure OpenAI Retail Pricing (USD per 1,000,000 tokens, Dec 2026 Global Standard)
    # Default reflects gpt-4.1-mini Global ($0.40/1M input, $1.60/1M output); CostCalculator also auto-matches model name.
    price_chat_input_per_1m: float = Field(default=0.40, ge=0.0)
    price_chat_output_per_1m: float = Field(default=1.60, ge=0.0)
    price_embedding_per_1m: float = Field(default=0.02, ge=0.0)

    @classmethod
    def from_env(cls, dotenv_path: str = ".env") -> Settings:
        """Build Settings by merging .env defaults with OS environment variables."""
        dotenv_vals = _load_dotenv_dict(dotenv_path)
        merged: dict[str, Any] = {}
        for field_name in cls.model_fields:
            env_val = os.environ.get(field_name.upper())
            if env_val is None:
                env_val = dotenv_vals.get(field_name.lower())
            if env_val is not None and env_val != "":
                merged[field_name] = env_val
        return cls(**merged)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance loaded from environment."""
    return Settings.from_env()
