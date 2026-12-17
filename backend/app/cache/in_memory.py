"""In-memory semantic vector cache with strict scope isolation, TTL, and LFU eviction.

Used for:
1. Fast, zero-dependency automated unit and API integration tests.
2. Single-node fallback if Azure Managed Redis provisioning is pending.

Eviction design:
- Following Biton & Friedman (2026), frequency-aware eviction outperforms pure LRU
  on Zipf-distributed LLM query streams. When `max_entries` is reached, expired items
  are purged first; if still full, the entry with the lowest `(hit_count, last_touch)`
  is evicted.
"""

from __future__ import annotations

import asyncio
import time

from backend.app.cache.base import (
    BaseSemanticCache,
    cosine_similarity,
    normalize_vector,
)
from backend.app.models.schemas import CacheEntry, CacheSearchMatch


class InMemorySemanticCache(BaseSemanticCache):
    """Thread/coroutine-safe in-memory semantic vector cache."""

    backend_name = "memory"

    def __init__(self, max_entries: int = 5000) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self._max_entries = max_entries
        # Partitioned by scope_key -> entry_id -> CacheEntry
        self._partitions: dict[str, dict[str, CacheEntry]] = {}
        self._lock = asyncio.Lock()

    def _purge_expired_unlocked(self, now: float) -> int:
        removed = 0
        empty_scopes: list[str] = []
        for scope_key, bucket in self._partitions.items():
            expired_ids = [eid for eid, item in bucket.items() if item.expires_at_epoch <= now]
            for eid in expired_ids:
                del bucket[eid]
                removed += 1
            if not bucket:
                empty_scopes.append(scope_key)
        for scope_key in empty_scopes:
            del self._partitions[scope_key]
        return removed

    def _total_count_unlocked(self) -> int:
        return sum(len(bucket) for bucket in self._partitions.values())

    def _evict_one_lfu_unlocked(self) -> None:
        victim_scope: str | None = None
        victim_id: str | None = None
        victim_key: tuple[int, float] | None = None

        for scope_key, bucket in self._partitions.items():
            for eid, entry in bucket.items():
                last_touch = entry.last_hit_epoch if entry.last_hit_epoch > 0 else entry.created_at_epoch
                candidate_key = (entry.hit_count, last_touch)
                if victim_key is None or candidate_key < victim_key:
                    victim_key = candidate_key
                    victim_scope = scope_key
                    victim_id = eid

        if victim_scope is not None and victim_id is not None:
            del self._partitions[victim_scope][victim_id]
            if not self._partitions[victim_scope]:
                del self._partitions[victim_scope]

    async def search(
        self,
        *,
        scope_key: str,
        query_embedding: list[float],
        threshold: float,
    ) -> tuple[CacheSearchMatch | None, float | None]:
        norm_query = normalize_vector(query_embedding)
        now = time.time()

        async with self._lock:
            bucket = self._partitions.get(scope_key)
            if not bucket:
                return None, None

            expired_ids: list[str] = []
            best_entry: CacheEntry | None = None
            best_sim: float | None = None

            for eid, entry in bucket.items():
                if entry.expires_at_epoch <= now:
                    expired_ids.append(eid)
                    continue
                sim = cosine_similarity(norm_query, entry.embedding, already_normalized=True)
                if best_sim is None or sim > best_sim:
                    best_sim = sim
                    best_entry = entry

            for eid in expired_ids:
                del bucket[eid]
            if not bucket:
                self._partitions.pop(scope_key, None)

            if best_entry is not None and best_sim is not None and best_sim >= threshold:
                best_entry.hit_count += 1
                best_entry.last_hit_epoch = now
                return CacheSearchMatch(entry=best_entry.model_copy(deep=True), similarity_score=best_sim), best_sim

            return None, best_sim

    async def store(self, entry: CacheEntry) -> None:
        normalized_entry = entry.model_copy(
            update={"embedding": normalize_vector(entry.embedding)},
            deep=True,
        )
        now = time.time()

        async with self._lock:
            self._purge_expired_unlocked(now)
            bucket = self._partitions.get(normalized_entry.scope_key)
            is_update = bucket is not None and normalized_entry.entry_id in bucket

            while not is_update and self._total_count_unlocked() >= self._max_entries:
                self._evict_one_lfu_unlocked()

            target_bucket = self._partitions.setdefault(normalized_entry.scope_key, {})
            target_bucket[normalized_entry.entry_id] = normalized_entry

    async def invalidate(
        self,
        *,
        tenant_id: str | None = None,
        prompt_version: str | None = None,
        flush_all: bool = False,
    ) -> int:
        async with self._lock:
            if flush_all:
                total = self._total_count_unlocked()
                self._partitions.clear()
                return total

            if tenant_id is None and prompt_version is None:
                return 0

            removed = 0
            empty_scopes: list[str] = []
            for scope_key, bucket in self._partitions.items():
                to_delete = [
                    eid
                    for eid, entry in bucket.items()
                    if (tenant_id is None or entry.tenant_id == tenant_id)
                    and (prompt_version is None or entry.prompt_version == prompt_version)
                ]
                for eid in to_delete:
                    del bucket[eid]
                    removed += 1
                if not bucket:
                    empty_scopes.append(scope_key)

            for scope_key in empty_scopes:
                del self._partitions[scope_key]
            return removed

    async def count(self) -> int:
        now = time.time()
        async with self._lock:
            self._purge_expired_unlocked(now)
            return self._total_count_unlocked()

    async def health_check(self) -> bool:
        return True
