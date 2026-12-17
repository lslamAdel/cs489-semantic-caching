"""Test-only ASGI client and deterministic provider doubles.

NOTE: These test doubles are used EXCLUSIVELY inside automated unit/integration tests
(`backend/tests/`). They are never imported by production application code or used to
fabricate Azure benchmark outputs.
"""

from __future__ import annotations

import json
import math
from typing import Any, Self
from urllib.parse import urlsplit

from fastapi import FastAPI

from backend.app.cache.base import cosine_similarity, normalize_vector
from backend.app.cache.redis_cache import unpack_float32_vector
from backend.app.services.llm_service import (
    BaseLLMProvider,
    ChatCompletionResult,
    EmbeddingResult,
)


class AsgiTestClient:
    """Lightweight pure-ASGI 3.0 client supporting FastAPI lifespan and JSON HTTP calls."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._lifespan_cm: Any | None = None

    async def __aenter__(self) -> Self:
        self._lifespan_cm = self._app.router.lifespan_context(self._app)
        await self._lifespan_cm.__aenter__()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self._lifespan_cm is not None:
            await self._lifespan_cm.__aexit__(exc_type, exc, tb)

    async def request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        parsed = urlsplit(path)
        raw_body = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        headers = [(b"accept", b"application/json")]
        if json_body is not None:
            headers.append((b"content-type", b"application/json"))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": parsed.path,
            "raw_path": parsed.path.encode("utf-8"),
            "query_string": parsed.query.encode("utf-8"),
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }

        sent = False
        status_code = 500
        chunks: list[bytes] = []

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await self._app(scope, receive, send)
        payload = json.loads(b"".join(chunks).decode("utf-8") or "{}")
        return status_code, payload


class DeterministicTestLLMProvider(BaseLLMProvider):
    """Deterministic TEST-ONLY embedding & chat provider mapping controlled topic vectors."""

    auth_mode = "test_double"

    def __init__(self, dim: int = 64) -> None:
        self._dim = dim
        self.embedding_calls = 0
        self.completion_calls = 0

    async def generate_embedding(self, text: str) -> EmbeddingResult:
        self.embedding_calls += 1
        low = text.lower()
        vec = [0.0] * self._dim

        # Orthogonal semantic basis axes for controlled paraphrase vs hard-negative unit testing
        if "managed identit" in low or ("authenticate" in low and "without storing" in low):
            vec[0] = 1.0
            vec[1] = 0.12 if "paraphrase" not in low else 0.15
        elif "sas token" in low or "user delegation sas" in low:
            # Hard-negative near-miss: shares Azure Blob topic (axis 0 partial), distinct primary axis 2!
            vec[0] = 0.55
            vec[2] = 0.835
        elif "nat gateway" in low:
            vec[3] = 1.0
        elif "private link" in low:
            vec[3] = 0.50
            vec[4] = 0.866
        else:
            # Deterministic character n-gram projection for arbitrary strings
            for idx, ch in enumerate(low):
                slot = (ord(ch) * 31 + idx * 7) % self._dim
                vec[slot] += 1.0

        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        unit = [v / norm for v in vec]
        return EmbeddingResult(
            embedding=unit,
            embedding_tokens=max(4, len(text.split()) + 2),
            latency_ms=8.5,
        )

    async def generate_completion(self, query: str) -> ChatCompletionResult:
        self.completion_calls += 1
        words = max(6, len(query.split()))
        return ChatCompletionResult(
            response_text=f"Verified technical explanation for: {query}",
            prompt_tokens=words + 24,
            completion_tokens=85,
            latency_ms=420.0,
        )


class FakeRediSearchPipeline:
    """Minimal async Redis pipeline mock for unit-testing RedisSemanticCache."""

    def __init__(self, parent: FakeRediSearchClient) -> None:
        self._parent = parent
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def hset(self, key: str, mapping: dict[str, Any]) -> FakeRediSearchPipeline:
        self._ops.append(("hset", (key,), {"mapping": mapping}))
        return self

    def expire(self, key: str, ttl: int) -> FakeRediSearchPipeline:
        self._ops.append(("expire", (key, ttl), {}))
        return self

    async def execute(self) -> list[Any]:
        out: list[Any] = []
        for name, args, kwargs in self._ops:
            if name == "hset":
                key = args[0]
                store = self._parent.hashes.setdefault(key, {})
                for fk, fv in kwargs["mapping"].items():
                    store[fk] = fv.encode("utf-8") if isinstance(fv, str) else fv
                out.append(1)
            elif name == "expire":
                self._parent.ttls[args[0]] = args[1]
                out.append(True)
        return out


class FakeRediSearchClient:
    """Simulates RediSearch FT.INFO, FT.CREATE, FT.SEARCH (COSINE distance), and HASH ops."""

    def __init__(self) -> None:
        self.index_created = False
        self.hashes: dict[str, dict[str, bytes]] = {}
        self.ttls: dict[str, int] = {}

    def pipeline(self, transaction: bool = True) -> FakeRediSearchPipeline:
        return FakeRediSearchPipeline(self)

    async def ping(self) -> bool:
        return True

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        cur = int(self.hashes[key].get(field, b"0").decode("utf-8"))
        nxt = cur + amount
        self.hashes[key][field] = str(nxt).encode("utf-8")
        return nxt

    async def hset(self, key: str, field: str, value: str) -> int:
        self.hashes[key][field] = value.encode("utf-8")
        return 1

    async def scan(self, cursor: int = 0, match: str = "*", count: int = 100) -> tuple[int, list[bytes]]:
        prefix = match.rstrip("*")
        keys = [k.encode("utf-8") for k in self.hashes if k.startswith(prefix)]
        return 0, keys

    async def hmget(self, key: bytes | str, *fields: str) -> list[bytes | None]:
        k = key.decode("utf-8") if isinstance(key, bytes) else key
        h = self.hashes.get(k, {})
        return [h.get(f) for f in fields]

    async def delete(self, key: bytes | str) -> int:
        k = key.decode("utf-8") if isinstance(key, bytes) else key
        if k in self.hashes:
            del self.hashes[k]
            self.ttls.pop(k, None)
            return 1
        return 0

    async def execute_command(self, *args: Any) -> Any:
        cmd = str(args[0]).upper()
        if cmd == "FT.INFO":
            if not self.index_created:
                raise RuntimeError("Unknown Index name")
            return [b"index_name", args[1]]
        if cmd == "FT.CREATE":
            self.index_created = True
            return b"OK"
        if cmd == "FT.SEARCH":
            query_str = str(args[2])
            # Extract query vector from PARAMS
            params_idx = args.index("PARAMS")
            vec_bytes = args[params_idx + 3]
            q_vec = normalize_vector(unpack_float32_vector(vec_bytes))

            # Extract unescaped scope_key from (@scope_key:{...} ...)
            raw_scope = query_str.split("@scope_key:{", 1)[1].split("}", 1)[0].replace("\\", "")

            best_key: str | None = None
            best_dist = 2.0
            for k, h in self.hashes.items():
                if h.get("scope_key", b"").decode("utf-8") != raw_scope:
                    continue
                stored_vec = unpack_float32_vector(h["embedding"])
                sim = cosine_similarity(q_vec, stored_vec, already_normalized=True)
                dist = 1.0 - sim
                if dist < best_dist:
                    best_dist = dist
                    best_key = k

            if best_key is None:
                return [0]

            h = self.hashes[best_key]
            flat_fields: list[bytes] = []
            for fk, fv in h.items():
                if fk == "embedding":
                    continue
                flat_fields.extend([fk.encode("utf-8"), fv])
            flat_fields.extend([b"vector_distance", f"{best_dist:.8f}".encode()])
            return [1, best_key.encode("utf-8"), flat_fields]
        raise NotImplementedError(f"Unsupported command {cmd}")

    async def aclose(self) -> None:
        return None
