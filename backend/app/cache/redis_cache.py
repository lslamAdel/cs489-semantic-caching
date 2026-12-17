"""Azure Managed Redis (and Redis Stack) RediSearch HNSW vector cache backend.

Architecture highlights:
- Uses native RediSearch `FT.CREATE` / `FT.SEARCH` HNSW index with FLOAT32 COSINE metric,
  shared across all Virtual Machine Scale Set (VMSS) instances behind the Azure Load Balancer.
- Supports Microsoft Entra ID Managed Identity authentication (`REDIS_AUTH_MODE="entra"`)
  over TLS port 10000 so zero Redis access keys need to be stored in code or VM files.
- Enforces composite `scope_key` TAG pre-filtering inside `FT.SEARCH` plus native Redis
  `EXPIRE` TTL per hash entry.
"""

from __future__ import annotations

import json
import logging
import re
import struct
import time
from typing import Any

from backend.app.cache.base import BaseSemanticCache, normalize_vector
from backend.app.config import Settings
from backend.app.models.schemas import CacheEntry, CacheSearchMatch

logger = logging.getLogger(__name__)

_REDIS_TAG_ESCAPE_RE = re.compile(r"([,\.<>{}\[\]\"':;!@#$%^&*\(\)\-\+=~\\/ ])")


def escape_redis_tag(value: str) -> str:
    """Escape special characters for RediSearch TAG filter queries."""
    return _REDIS_TAG_ESCAPE_RE.sub(r"\\\1", value)


def pack_float32_vector(vec: list[float]) -> bytes:
    """Pack float list into IEEE-754 little-endian FLOAT32 bytes expected by RediSearch."""
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack_float32_vector(raw: bytes) -> list[float]:
    """Unpack IEEE-754 little-endian FLOAT32 bytes into Python floats."""
    count = len(raw) // 4
    return list(struct.unpack(f"<{count}f", raw))


class RedisSemanticCache(BaseSemanticCache):
    """Distributed HNSW semantic vector cache backed by Azure Managed Redis."""

    backend_name = "redis"
    _KEY_PREFIX = "semcache:entry:"

    def __init__(self, settings: Settings, redis_client: Any | None = None) -> None:
        self._settings = settings
        self._client = redis_client
        self._credential: Any | None = None
        self._index_ready = False
        self._dim = settings.azure_openai_embedding_dimensions
        self._index_name = settings.redis_index_name

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client

        import redis.asyncio as redis_async

        if self._settings.redis_auth_mode == "entra":
            from azure.identity.aio import DefaultAzureCredential

            if not self._settings.azure_redis_host or not self._settings.azure_redis_entra_principal_id:
                raise RuntimeError(
                    "REDIS_AUTH_MODE='entra' requires AZURE_REDIS_HOST and AZURE_REDIS_ENTRA_PRINCIPAL_ID."
                )
            kwargs: dict[str, Any] = {}
            if self._settings.azure_client_id:
                kwargs["managed_identity_client_id"] = self._settings.azure_client_id
            self._credential = DefaultAzureCredential(**kwargs)
            token = await self._credential.get_token("https://redis.azure.com/.default")
            self._client = redis_async.Redis(
                host=self._settings.azure_redis_host,
                port=self._settings.azure_redis_port,
                username=self._settings.azure_redis_entra_principal_id,
                password=token.token,
                ssl=True,
                decode_responses=False,
                socket_timeout=5.0,
                socket_connect_timeout=5.0,
            )
        else:
            self._client = redis_async.from_url(
                self._settings.redis_url,
                decode_responses=False,
                socket_timeout=5.0,
                socket_connect_timeout=5.0,
            )
        return self._client

    async def ensure_index(self) -> None:
        """Idempotently create the RediSearch HNSW vector + TAG index."""
        if self._index_ready:
            return
        client = await self._get_client()
        try:
            await client.execute_command("FT.INFO", self._index_name)
            self._index_ready = True
            return
        except (RuntimeError, OSError) as exc:
            logger.debug("RediSearch index '%s' not found yet (%s); creating...", self._index_name, exc)
        except Exception as exc:  # noqa: BLE001
            logger.debug("RediSearch FT.INFO check returned '%s'; creating index...", exc)

        # Create HNSW index over HASH entries with prefix semcache:entry:
        await client.execute_command(
            "FT.CREATE",
            self._index_name,
            "ON",
            "HASH",
            "PREFIX",
            "1",
            self._KEY_PREFIX,
            "SCHEMA",
            "scope_key",
            "TAG",
            "tenant_id",
            "TAG",
            "prompt_version",
            "TAG",
            "expires_at_epoch",
            "NUMERIC",
            "embedding",
            "VECTOR",
            "HNSW",
            "6",
            "TYPE",
            "FLOAT32",
            "DIM",
            str(self._dim),
            "DISTANCE_METRIC",
            "COSINE",
        )
        self._index_ready = True
        logger.info("Created RediSearch HNSW index '%s' (dim=%d)", self._index_name, self._dim)

    async def search(
        self,
        *,
        scope_key: str,
        query_embedding: list[float],
        threshold: float,
    ) -> tuple[CacheSearchMatch | None, float | None]:
        await self.ensure_index()
        client = await self._get_client()

        norm_vec = normalize_vector(query_embedding)
        vec_bytes = pack_float32_vector(norm_vec)
        now = time.time()
        escaped_scope = escape_redis_tag(scope_key)

        # Pre-filter strictly by composite scope_key and non-expired timestamp
        filter_expr = f"(@scope_key:{{{escaped_scope}}} @expires_at_epoch:[{now} +inf])"
        knn_query = f"{filter_expr}=>[KNN 3 @embedding $vec AS vector_distance]"

        return_fields = (
            "entry_id",
            "scope_key",
            "tenant_id",
            "model_deployment",
            "embedding_deployment",
            "prompt_version",
            "query_text",
            "response_text",
            "prompt_tokens_saved_estimate",
            "completion_tokens_saved_estimate",
            "created_at_epoch",
            "expires_at_epoch",
            "hit_count",
            "metadata_json",
            "vector_distance",
        )

        raw_res = await client.execute_command(
            "FT.SEARCH",
            self._index_name,
            knn_query,
            "PARAMS",
            "2",
            "vec",
            vec_bytes,
            "SORTBY",
            "vector_distance",
            "ASC",
            "RETURN",
            str(len(return_fields)),
            *return_fields,
            "LIMIT",
            "0",
            "1",
            "DIALECT",
            "2",
        )

        return await self._parse_search_result(client, raw_res, norm_vec, threshold, now)

    async def _parse_search_result(
        self,
        client: Any,
        raw_res: Any,
        norm_vec: list[float],
        threshold: float,
        now: float,
    ) -> tuple[CacheSearchMatch | None, float | None]:
        if not raw_res or int(raw_res[0]) == 0 or len(raw_res) < 3:
            return None, None

        redis_key = raw_res[1].decode("utf-8") if isinstance(raw_res[1], bytes) else str(raw_res[1])
        field_list = raw_res[2]
        fields: dict[str, Any] = {}
        for idx in range(0, len(field_list), 2):
            k = field_list[idx].decode("utf-8") if isinstance(field_list[idx], bytes) else str(field_list[idx])
            v = field_list[idx + 1]
            fields[k] = v.decode("utf-8") if isinstance(v, bytes) else v

        # RediSearch COSINE distance = 1 - cosine_similarity
        distance = float(fields.get("vector_distance", 1.0))
        similarity = max(-1.0, min(1.0, 1.0 - distance))

        if similarity < threshold:
            return None, similarity

        new_hits = int(await client.hincrby(redis_key, "hit_count", 1))
        await client.hset(redis_key, "last_hit_epoch", str(now))

        metadata_raw = fields.get("metadata_json", "{}")
        entry = CacheEntry(
            entry_id=str(fields["entry_id"]),
            scope_key=str(fields["scope_key"]),
            tenant_id=str(fields["tenant_id"]),
            model_deployment=str(fields.get("model_deployment", "")),
            embedding_deployment=str(fields.get("embedding_deployment", "")),
            prompt_version=str(fields.get("prompt_version", "v1.0")),
            query_text=str(fields["query_text"]),
            response_text=str(fields["response_text"]),
            embedding=norm_vec,
            prompt_tokens_saved_estimate=int(fields.get("prompt_tokens_saved_estimate", 0)),
            completion_tokens_saved_estimate=int(fields.get("completion_tokens_saved_estimate", 0)),
            created_at_epoch=float(fields.get("created_at_epoch", now)),
            expires_at_epoch=float(fields.get("expires_at_epoch", now + 3600)),
            hit_count=new_hits,
            last_hit_epoch=now,
            metadata=json.loads(metadata_raw) if metadata_raw else {},
        )
        return CacheSearchMatch(entry=entry, similarity_score=similarity), similarity

    async def store(self, entry: CacheEntry) -> None:
        await self.ensure_index()
        client = await self._get_client()

        norm_vec = normalize_vector(entry.embedding)
        ttl = max(1, round(entry.expires_at_epoch - time.time()))
        redis_key = f"{self._KEY_PREFIX}{entry.entry_id}"

        mapping: dict[str, bytes | str] = {
            "entry_id": entry.entry_id,
            "scope_key": entry.scope_key,
            "tenant_id": entry.tenant_id,
            "model_deployment": entry.model_deployment,
            "embedding_deployment": entry.embedding_deployment,
            "prompt_version": entry.prompt_version,
            "query_text": entry.query_text,
            "response_text": entry.response_text,
            "embedding": pack_float32_vector(norm_vec),
            "prompt_tokens_saved_estimate": str(entry.prompt_tokens_saved_estimate),
            "completion_tokens_saved_estimate": str(entry.completion_tokens_saved_estimate),
            "created_at_epoch": str(entry.created_at_epoch),
            "expires_at_epoch": str(entry.expires_at_epoch),
            "hit_count": str(entry.hit_count),
            "last_hit_epoch": str(entry.last_hit_epoch),
            "metadata_json": json.dumps(entry.metadata, ensure_ascii=False),
        }

        pipe = client.pipeline(transaction=True)
        pipe.hset(redis_key, mapping=mapping)
        pipe.expire(redis_key, ttl)
        await pipe.execute()

    async def invalidate(
        self,
        *,
        tenant_id: str | None = None,
        prompt_version: str | None = None,
        flush_all: bool = False,
    ) -> int:
        client = await self._get_client()
        deleted = 0
        cursor = 0
        while True:
            cursor, keys = await client.scan(cursor=cursor, match=f"{self._KEY_PREFIX}*", count=200)
            for key in keys:
                if flush_all:
                    deleted += int(await client.delete(key))
                    continue
                vals = await client.hmget(key, "tenant_id", "prompt_version")
                k_tenant = vals[0].decode("utf-8") if isinstance(vals[0], bytes) else vals[0]
                k_pver = vals[1].decode("utf-8") if isinstance(vals[1], bytes) else vals[1]
                if (tenant_id is None or k_tenant == tenant_id) and (
                    prompt_version is None or k_pver == prompt_version
                ):
                    deleted += int(await client.delete(key))
            if int(cursor) == 0:
                break
        return deleted

    async def count(self) -> int:
        client = await self._get_client()
        total = 0
        cursor = 0
        while True:
            cursor, keys = await client.scan(cursor=cursor, match=f"{self._KEY_PREFIX}*", count=500)
            total += len(keys)
            if int(cursor) == 0:
                break
        return total

    async def health_check(self) -> bool:
        try:
            client = await self._get_client()
            pong = await client.ping()
            return bool(pong)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis health check failed: %s", exc)
            return False

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self._credential is not None:
            await self._credential.close()
            self._credential = None
