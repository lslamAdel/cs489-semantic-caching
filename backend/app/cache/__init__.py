"""Pluggable semantic cache backends (Azure Managed Redis HNSW & In-Memory LFU+TTL)."""

from backend.app.cache.base import (
    BaseSemanticCache,
    build_scope_key,
    cosine_similarity,
    normalize_vector,
)
from backend.app.cache.in_memory import InMemorySemanticCache
from backend.app.cache.redis_cache import RedisSemanticCache

__all__ = [
    "BaseSemanticCache",
    "InMemorySemanticCache",
    "RedisSemanticCache",
    "build_scope_key",
    "cosine_similarity",
    "normalize_vector",
]
