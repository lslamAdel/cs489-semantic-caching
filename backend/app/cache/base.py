"""Abstract interface and cryptographic scope isolation helpers for semantic caching."""

from __future__ import annotations

import hashlib
import math
import operator
from abc import ABC, abstractmethod

from backend.app.models.schemas import CacheEntry, CacheSearchMatch

try:
    import numpy as _np
except ImportError:  # pragma: no cover - graceful pure-Python fallback
    _np = None  # type: ignore[assignment]


def build_scope_key(
    *,
    tenant_id: str,
    scope: str,
    user_id: str | None,
    model_deployment: str,
    embedding_deployment: str,
    prompt_version: str,
    system_prompt: str,
) -> str:
    """Build an isolated cache partition key preventing cross-tenant & version leakage.

    Any change to tenant, user_private user_id, LLM deployment, embedding deployment,
    prompt_version, or system_prompt produces a distinct scope_key so stale or
    cross-tenant responses can never match.
    """
    if scope == "user_private":
        if not user_id or not user_id.strip():
            raise ValueError("user_id is required when scope='user_private'.")
        subject_part = f"tenant:{tenant_id}|user:{user_id.strip()}"
    else:
        subject_part = f"tenant:{tenant_id}|shared"

    sys_hash = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12]
    raw_scope = (
        f"{subject_part}|chat:{model_deployment}|emb:{embedding_deployment}"
        f"|pver:{prompt_version}|sys:{sys_hash}"
    )
    # Deterministic URL/Redis-Tag-safe digest + readable prefix
    digest = hashlib.sha256(raw_scope.encode("utf-8")).hexdigest()[:20]
    safe_tenant = "".join(ch for ch in tenant_id if ch.isalnum() or ch in ("_", "-"))[:24]
    return f"{safe_tenant}_{scope}_{prompt_version}_{digest}"


def normalize_vector(vec: list[float]) -> list[float]:
    """L2-normalize an embedding vector so cosine similarity reduces to dot product."""
    if not vec:
        raise ValueError("Embedding vector must not be empty.")
    if _np is not None:
        arr = _np.asarray(vec, dtype=_np.float32)
        norm = float(_np.linalg.norm(arr))
        if norm <= 1e-12:
            raise ValueError("Embedding vector has zero norm.")
        return (arr / norm).tolist()

    norm_sq = sum(x * x for x in vec)
    norm = math.sqrt(norm_sq)
    if norm <= 1e-12:
        raise ValueError("Embedding vector has zero norm.")
    inv = 1.0 / norm
    return [x * inv for x in vec]


def cosine_similarity(vec_a: list[float], vec_b: list[float], *, already_normalized: bool = False) -> float:
    """Compute cosine similarity in [-1.0, 1.0] between two equal-length vectors."""
    if len(vec_a) != len(vec_b):
        raise ValueError(f"Vector dimension mismatch: {len(vec_a)} != {len(vec_b)}")
    u = vec_a if already_normalized else normalize_vector(vec_a)
    v = vec_b if already_normalized else normalize_vector(vec_b)
    if _np is not None:
        sim = float(_np.dot(_np.asarray(u, dtype=_np.float32), _np.asarray(v, dtype=_np.float32)))
    else:
        sim = float(sum(map(operator.mul, u, v)))
    return max(-1.0, min(1.0, sim))


class BaseSemanticCache(ABC):
    """Contract implemented by all semantic vector cache backends."""

    backend_name: str = "abstract"

    @abstractmethod
    async def search(
        self,
        *,
        scope_key: str,
        query_embedding: list[float],
        threshold: float,
    ) -> tuple[CacheSearchMatch | None, float | None]:
        """Search for the highest-similarity non-expired entry within `scope_key`.

        Returns:
            (match_or_none, top_similarity_seen_or_none)
            Providing `top_similarity_seen` even on cache misses allows threshold
            calibration and observability logging of near-misses.
        """

    @abstractmethod
    async def store(self, entry: CacheEntry) -> None:
        """Insert or update a semantic cache entry respecting TTL and capacity limits."""

    @abstractmethod
    async def invalidate(
        self,
        *,
        tenant_id: str | None = None,
        prompt_version: str | None = None,
        flush_all: bool = False,
    ) -> int:
        """Remove matching cache entries and return the number of deleted entries."""

    @abstractmethod
    async def count(self) -> int:
        """Return total number of active (non-expired) entries in the cache."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the cache backend is reachable and operational."""

    async def close(self) -> None:
        """Release underlying network connections if applicable."""
        return
