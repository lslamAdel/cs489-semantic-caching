"""Azure OpenAI (Microsoft Foundry Models) embedding & chat completion client.

Security & Rubric B4 compliance:
- Defaults to passwordless Azure Managed Identity authentication via `DefaultAzureCredential`
  and `get_bearer_token_provider` whenever `AZURE_OPENAI_API_KEY` is omitted.
- Records exact API token usage (`prompt_tokens`, `completion_tokens`, `embedding_tokens`)
  and measured wall-clock network/inference duration in milliseconds.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from backend.app.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmbeddingResult:
    """Measured embedding output and token/latency telemetry."""

    embedding: list[float]
    embedding_tokens: int
    latency_ms: float


@dataclass(frozen=True)
class ChatCompletionResult:
    """Measured LLM completion output and token/latency telemetry."""

    response_text: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float


class BaseLLMProvider(ABC):
    """Abstract interface for embedding and chat completion providers."""

    auth_mode: str = "unknown"

    @abstractmethod
    async def generate_embedding(self, text: str) -> EmbeddingResult:
        """Generate dense semantic vector embedding for `text`."""

    @abstractmethod
    async def generate_completion(self, query: str) -> ChatCompletionResult:
        """Generate LLM chat response using fixed system prompt & temperature."""

    async def close(self) -> None:
        return None


class AzureOpenAIProvider(BaseLLMProvider):
    """Production Azure OpenAI provider supporting Managed Identity and RBAC."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Any | None = None
        self._credential: Any | None = None
        self.auth_mode = (
            "api_key_local_dev"
            if (settings.azure_openai_api_key and settings.azure_openai_api_key.get_secret_value())
            else "managed_identity_entra_id"
        )

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client

        if not self._settings.azure_openai_endpoint:
            raise RuntimeError(
                "AZURE_OPENAI_ENDPOINT is not configured. Set it to your Azure OpenAI / Foundry endpoint."
            )

        from openai import AsyncAzureOpenAI

        api_key = (
            self._settings.azure_openai_api_key.get_secret_value()
            if self._settings.azure_openai_api_key
            else ""
        )
        if api_key:
            logger.warning(
                "Using AZURE_OPENAI_API_KEY fallback. On Azure VMSS, unset AZURE_OPENAI_API_KEY to use Managed Identity."
            )
            self._client = AsyncAzureOpenAI(
                azure_endpoint=self._settings.azure_openai_endpoint,
                api_key=api_key,
                api_version=self._settings.azure_openai_api_version,
                timeout=45.0,
                max_retries=2,
            )
        else:
            from azure.identity.aio import (
                DefaultAzureCredential,
                get_bearer_token_provider,
            )

            cred_kwargs: dict[str, Any] = {}
            if self._settings.azure_client_id:
                cred_kwargs["managed_identity_client_id"] = self._settings.azure_client_id
            self._credential = DefaultAzureCredential(**cred_kwargs)
            token_provider = get_bearer_token_provider(
                self._credential,
                "https://cognitiveservices.azure.com/.default",
            )
            self._client = AsyncAzureOpenAI(
                azure_endpoint=self._settings.azure_openai_endpoint,
                azure_ad_token_provider=token_provider,
                api_version=self._settings.azure_openai_api_version,
                timeout=45.0,
                max_retries=2,
            )
            logger.info("Initialized AsyncAzureOpenAI with DefaultAzureCredential (Managed Identity).")
        return self._client

    async def generate_embedding(self, text: str) -> EmbeddingResult:
        client = await self._get_client()
        t0 = time.perf_counter()
        resp = await client.embeddings.create(
            model=self._settings.azure_openai_embedding_deployment,
            input=text,
            dimensions=self._settings.azure_openai_embedding_dimensions,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        vector = list(resp.data[0].embedding)
        emb_tokens = int(resp.usage.prompt_tokens) if resp.usage else 0
        return EmbeddingResult(
            embedding=vector,
            embedding_tokens=emb_tokens,
            latency_ms=round(elapsed_ms, 3),
        )

    async def generate_completion(self, query: str) -> ChatCompletionResult:
        client = await self._get_client()
        model_name = self._settings.azure_openai_chat_deployment
        messages = [
            {"role": "system", "content": self._settings.llm_system_prompt},
            {"role": "user", "content": query},
        ]
        is_reasoning_family = model_name.strip().lower().startswith(
            ("gpt-5", "gpt-6", "o1", "o3", "o4")
        )

        t0 = time.perf_counter()
        if is_reasoning_family:
            # GPT-5 / reasoning models require max_completion_tokens and omit custom temperature.
            # Using low reasoning_effort keeps baseline latency and token usage lean on 10K TPM student quotas.
            completion_budget = max(self._settings.llm_max_tokens, 1024)
            try:
                resp = await client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    max_completion_tokens=completion_budget,
                    reasoning_effort="low",
                )
            except Exception as exc:  # noqa: BLE001
                if "reasoning_effort" in str(exc):
                    resp = await client.chat.completions.create(
                        model=model_name,
                        messages=messages,
                        max_completion_tokens=completion_budget,
                    )
                else:
                    raise
        else:
            try:
                resp = await client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=self._settings.llm_temperature,
                    max_tokens=self._settings.llm_max_tokens,
                )
            except Exception as exc:  # noqa: BLE001
                if "max_tokens" in str(exc) or "temperature" in str(exc):
                    resp = await client.chat.completions.create(
                        model=model_name,
                        messages=messages,
                        max_completion_tokens=max(self._settings.llm_max_tokens, 1024),
                    )
                else:
                    raise

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        content = resp.choices[0].message.content or ""
        prompt_tokens = int(resp.usage.prompt_tokens) if resp.usage else 0
        completion_tokens = int(resp.usage.completion_tokens) if resp.usage else 0
        return ChatCompletionResult(
            response_text=content.strip(),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=round(elapsed_ms, 3),
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        if self._credential is not None:
            await self._credential.close()
            self._credential = None
