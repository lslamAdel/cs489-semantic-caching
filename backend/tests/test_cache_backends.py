"""Unit tests for InMemorySemanticCache (LFU+TTL) and RedisSemanticCache (RediSearch HNSW)."""

from __future__ import annotations

import time
import unittest

from backend.app.cache.in_memory import InMemorySemanticCache
from backend.app.cache.redis_cache import RedisSemanticCache
from backend.app.config import Settings
from backend.app.models.schemas import CacheEntry
from backend.tests.test_helpers import FakeRediSearchClient


def _make_entry(
    entry_id: str,
    vec: list[float],
    *,
    scope_key: str = "public_shared_v1_abc",
    tenant_id: str = "public",
    ttl_offset: float = 3600.0,
) -> CacheEntry:
    now = time.time()
    return CacheEntry(
        entry_id=entry_id,
        scope_key=scope_key,
        tenant_id=tenant_id,
        model_deployment="gpt-4o-mini",
        embedding_deployment="text-embedding-3-small",
        prompt_version="v1.0",
        query_text=f"Query {entry_id}",
        response_text=f"Answer {entry_id}",
        embedding=vec,
        prompt_tokens_saved_estimate=40,
        completion_tokens_saved_estimate=90,
        created_at_epoch=now,
        expires_at_epoch=now + ttl_offset,
    )


class TestSemanticCacheBackends(unittest.IsolatedAsyncioTestCase):
    async def test_in_memory_threshold_and_ttl_expiration(self) -> None:
        cache = InMemorySemanticCache(max_entries=10)
        await cache.store(_make_entry("e1", [1.0, 0.0, 0.0, 0.0], ttl_offset=60.0))
        await cache.store(_make_entry("expired", [0.0, 1.0, 0.0, 0.0], ttl_offset=-1.0))

        # High-similarity vector hits e1
        match, sim = await cache.search(
            scope_key="public_shared_v1_abc",
            query_embedding=[0.98, 0.15, 0.0, 0.0],
            threshold=0.85,
        )
        self.assertIsNotNone(match)
        assert match is not None and sim is not None
        self.assertEqual(match.entry.entry_id, "e1")
        self.assertGreaterEqual(sim, 0.98)

        # Expired entry is purged and cannot hit
        exp_match, _ = await cache.search(
            scope_key="public_shared_v1_abc",
            query_embedding=[0.0, 1.0, 0.0, 0.0],
            threshold=0.85,
        )
        self.assertIsNone(exp_match)
        self.assertEqual(await cache.count(), 1)

    async def test_in_memory_lfu_eviction_preserves_frequently_hit_entry(self) -> None:
        cache = InMemorySemanticCache(max_entries=2)
        await cache.store(_make_entry("hot_key", [1.0, 0.0, 0.0, 0.0]))
        await cache.store(_make_entry("cold_key", [0.0, 1.0, 0.0, 0.0]))

        # Trigger 2 cache hits on hot_key so its hit_count > cold_key
        await cache.search(
            scope_key="public_shared_v1_abc",
            query_embedding=[1.0, 0.0, 0.0, 0.0],
            threshold=0.90,
        )
        await cache.search(
            scope_key="public_shared_v1_abc",
            query_embedding=[1.0, 0.0, 0.0, 0.0],
            threshold=0.90,
        )

        # Storing a 3rd entry must evict cold_key (hit_count=0) and preserve hot_key (hit_count=2)
        await cache.store(_make_entry("new_key", [0.0, 0.0, 1.0, 0.0]))
        self.assertEqual(await cache.count(), 2)

        hot_match, _ = await cache.search(
            scope_key="public_shared_v1_abc",
            query_embedding=[1.0, 0.0, 0.0, 0.0],
            threshold=0.90,
        )
        cold_match, _ = await cache.search(
            scope_key="public_shared_v1_abc",
            query_embedding=[0.0, 1.0, 0.0, 0.0],
            threshold=0.90,
        )
        self.assertIsNotNone(hot_match)
        self.assertIsNone(cold_match)

    async def test_redis_semantic_cache_hnsw_protocol_and_scope_filter(self) -> None:
        settings = Settings(azure_openai_embedding_dimensions=64, similarity_threshold=0.86)
        fake_redis = FakeRediSearchClient()
        redis_cache = RedisSemanticCache(settings, redis_client=fake_redis)

        base_vec = [1.0] + [0.0] * 63
        close_vec = [0.97, 0.24] + [0.0] * 62

        self.assertTrue(await redis_cache.health_check())
        await redis_cache.store(
            _make_entry("r1", base_vec, scope_key="tenantA_shared_v1_111", tenant_id="tenantA")
        )
        self.assertTrue(fake_redis.index_created)
        self.assertEqual(await redis_cache.count(), 1)

        # Different tenant scope_key must NOT match even with identical vector
        cross_match, _ = await redis_cache.search(
            scope_key="tenantB_shared_v1_222",
            query_embedding=base_vec,
            threshold=0.80,
        )
        self.assertIsNone(cross_match)

        # Matching tenant scope_key with paraphrase-close vector must HIT and increment hit_count
        hit_match, sim = await redis_cache.search(
            scope_key="tenantA_shared_v1_111",
            query_embedding=close_vec,
            threshold=0.86,
        )
        self.assertIsNotNone(hit_match)
        assert hit_match is not None and sim is not None
        self.assertEqual(hit_match.entry.entry_id, "r1")
        self.assertEqual(hit_match.entry.hit_count, 1)
        self.assertGreater(sim, 0.95)

        deleted = await redis_cache.invalidate(tenant_id="tenantA")
        self.assertEqual(deleted, 1)
        self.assertEqual(await redis_cache.count(), 0)


if __name__ == "__main__":
    unittest.main()
