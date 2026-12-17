"""End-to-end ASGI FastAPI integration, calibration, and 10-metric evaluation tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.app.cache.in_memory import InMemorySemanticCache
from backend.app.config import Settings
from backend.app.main import create_app
from backend.app.services.orchestrator import AzureInstanceIdentity
from backend.app.services.storage_service import BlobStorageService
from backend.tests.test_helpers import AsgiTestClient, DeterministicTestLLMProvider
from experiments.calibrate_threshold import calibrate_on_validation
from experiments.evaluation import (
    evaluate_runs,
    generate_charts,
    write_comparison_artifacts,
)


class FakeBlobStorage(BlobStorageService):
    """In-memory Blob Storage test double verifying direct upload_json / upload_bytes calls."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.uploaded: dict[str, bytes] = {}

    @property
    def is_configured(self) -> bool:
        return True

    async def upload_bytes(
        self,
        *,
        container_name: str,
        blob_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        key = f"{container_name}/{blob_name}"
        self.uploaded[key] = data
        return f"https://fakeblob.blob.core.windows.net/{key}"


class TestFastApiPipelineAndEvaluation(unittest.IsolatedAsyncioTestCase):
    async def test_end_to_end_miss_hit_hard_negative_bypass_and_blob_flush(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            settings = Settings(
                app_env="test",
                azure_openai_endpoint="https://test-aoai.openai.azure.com/",
                azure_openai_embedding_dimensions=64,
                similarity_threshold=0.86,
                local_metrics_log_path=str(Path(tmpdir) / "metrics.jsonl"),
            )
            cache = InMemorySemanticCache(max_entries=100)
            llm = DeterministicTestLLMProvider(dim=64)
            storage = FakeBlobStorage(settings)
            identity = AzureInstanceIdentity(
                instance_name="vmss-semcache_0",
                availability_zone="1",
                vm_size="Standard_B2ats_v2",
            )
            app = create_app(
                settings=settings,
                cache_override=cache,
                llm_override=llm,
                storage_override=storage,
                identity_override=identity,
            )

            async with AsgiTestClient(app) as client:
                # 1. Health probe reports VMSS instance & Availability Zone 1
                code, health = await client.request("GET", "/health")
                self.assertEqual(code, 200)
                self.assertEqual(health["status"], "healthy")
                self.assertEqual(health["instance_name"], "vmss-semcache_0")
                self.assertEqual(health["availability_zone"], "1")

                # 2. Approach A (Baseline): sends directly to LLM, zero cache entries stored
                code, base_res = await client.request(
                    "POST",
                    "/api/v1/query",
                    {
                        "query": "How do Azure Managed Identities eliminate hardcoded credentials?",
                        "mode": "baseline",
                        "tenant_id": "team_a",
                    },
                )
                self.assertEqual(code, 200)
                self.assertEqual(base_res["source"], "llm")
                self.assertFalse(base_res["cache_hit"])
                self.assertEqual(llm.completion_calls, 1)
                self.assertEqual(await cache.count(), 0)

                # 3. Approach B (Semantic Cache) — Cold MISS populates cache
                code, miss_res = await client.request(
                    "POST",
                    "/api/v1/query",
                    {
                        "query": "How do Azure Managed Identities eliminate hardcoded credentials?",
                        "mode": "semantic_cache",
                        "tenant_id": "team_a",
                        "metadata": {"intent_id": "azure_mi"},
                    },
                )
                self.assertEqual(code, 200)
                self.assertFalse(miss_res["cache_hit"])
                self.assertEqual(miss_res["source"], "llm")
                self.assertEqual(llm.completion_calls, 2)
                self.assertEqual(await cache.count(), 1)

                # 4. Paraphrased query -> Semantic HIT (avoids LLM call, cuts latency & cost!)
                code, hit_res = await client.request(
                    "POST",
                    "/api/v1/query",
                    {
                        "query": "Explain how an Azure VM uses Managed Identity to authenticate without storing keys.",
                        "mode": "semantic_cache",
                        "tenant_id": "team_a",
                    },
                )
                self.assertEqual(code, 200)
                self.assertTrue(hit_res["cache_hit"])
                self.assertEqual(hit_res["source"], "semantic_cache")
                self.assertGreaterEqual(hit_res["similarity_score"], 0.86)
                self.assertEqual(llm.completion_calls, 2)  # No new LLM call!
                self.assertGreater(hit_res["cost_usd"]["estimated_avoided_llm_cost_usd"], 0.0)

                # 5. Hard-negative near-miss ("Same topic, different question") -> Safe MISS!
                code, hn_res = await client.request(
                    "POST",
                    "/api/v1/query",
                    {
                        "query": "How do User Delegation SAS tokens grant temporary access to an Azure Blob?",
                        "mode": "semantic_cache",
                        "tenant_id": "team_a",
                    },
                )
                self.assertEqual(code, 200)
                self.assertFalse(hn_res["cache_hit"])
                self.assertLess(hn_res["similarity_score"], 0.86)
                self.assertEqual(llm.completion_calls, 3)

                # 6. Different tenant -> Isolated MISS (no cross-tenant leakage!)
                code, cross_res = await client.request(
                    "POST",
                    "/api/v1/query",
                    {
                        "query": "How do Azure Managed Identities eliminate hardcoded credentials?",
                        "mode": "semantic_cache",
                        "tenant_id": "team_b",
                    },
                )
                self.assertEqual(code, 200)
                self.assertFalse(cross_res["cache_hit"])

                # 7. Time-sensitive query -> Guardrail BYPASS
                code, bypass_res = await client.request(
                    "POST",
                    "/api/v1/query",
                    {
                        "query": "What is the current time in Cairo right now?",
                        "mode": "semantic_cache",
                        "tenant_id": "team_a",
                    },
                )
                self.assertEqual(code, 200)
                self.assertFalse(bypass_res["cache_hit"])
                self.assertTrue(bypass_res["cache_bypassed"])
                self.assertEqual(bypass_res["bypass_reason"], "time_sensitive_query")

                # 8. Metrics summary & direct flush to Azure Blob Storage `results/`
                code, metrics = await client.request("GET", "/api/v1/metrics")
                self.assertEqual(code, 200)
                self.assertEqual(metrics["total_requests"], 6)
                self.assertEqual(metrics["cache_hits"], 1)
                self.assertEqual(metrics["cache_bypassed"], 1)

                code, flush_out = await client.request("POST", "/api/v1/metrics/flush-to-blob")
                self.assertEqual(code, 200)
                self.assertTrue(flush_out["uploaded"])
                self.assertEqual(len(storage.uploaded), 1)

    async def test_threshold_calibration_and_ten_metric_evaluation_charts(self) -> None:
        settings = Settings(azure_openai_embedding_dimensions=64)
        llm = DeterministicTestLLMProvider(dim=64)
        val_sample: list[dict[str, Any]] = [
            {"query_id": "v1", "query": "How do Azure Managed Identities eliminate credentials?", "intent_id": "mi", "category": "canonical_seed", "should_cache": True},
            {"query_id": "v2", "query": "Explain how Managed Identity authenticates without storing keys.", "intent_id": "mi", "category": "paraphrase", "should_cache": True},
            {"query_id": "v3", "query": "How do User Delegation SAS tokens work?", "intent_id": "sas", "category": "hard_negative_near_miss", "should_cache": True},
            {"query_id": "v4", "query": "What is the current time right now?", "intent_id": "time", "category": "non_cacheable", "should_cache": False},
        ]
        cal_report = await calibrate_on_validation(
            val_sample,
            llm_provider=llm,
            settings=settings,
            max_incorrect_hit_rate=0.05,
        )
        self.assertGreaterEqual(cal_report["selected_threshold"], 0.70)
        self.assertEqual(cal_report["selected_metrics"]["incorrect_hits"], 0)
        self.assertEqual(cal_report["selected_metrics"]["correct_hits"], 1)

        # Verify evaluation & 4-chart generator over synthetic test pairs
        base_recs = [
            {
                "query_id": "q1",
                "query": "Q1",
                "intent_id": "i1",
                "category": "canonical_seed",
                "should_cache": True,
                "api_response": {
                    "response_text": "Azure Managed Identity uses Entra tokens.",
                    "source": "llm",
                    "cache_hit": False,
                    "cache_bypassed": False,
                    "latency_ms": {"total_ms": 950.0},
                    "tokens": {"prompt_tokens": 40, "completion_tokens": 100, "embedding_tokens": 0},
                    "cost_usd": {"total_cost_usd": 0.000066, "embedding_cost_usd": 0.0},
                },
            },
            {
                "query_id": "q2",
                "query": "Q1 paraphrase",
                "intent_id": "i1",
                "category": "paraphrase",
                "should_cache": True,
                "api_response": {
                    "response_text": "Azure Managed Identity uses Entra tokens securely.",
                    "source": "llm",
                    "cache_hit": False,
                    "cache_bypassed": False,
                    "latency_ms": {"total_ms": 1020.0},
                    "tokens": {"prompt_tokens": 42, "completion_tokens": 105, "embedding_tokens": 0},
                    "cost_usd": {"total_cost_usd": 0.0000693, "embedding_cost_usd": 0.0},
                },
            },
        ]
        prop_recs = [
            {
                "query_id": "q1",
                "query": "Q1",
                "intent_id": "i1",
                "category": "canonical_seed",
                "should_cache": True,
                "api_response": {
                    "response_text": "Azure Managed Identity uses Entra tokens.",
                    "source": "llm",
                    "cache_hit": False,
                    "cache_bypassed": False,
                    "latency_ms": {"total_ms": 980.0},
                    "tokens": {"prompt_tokens": 40, "completion_tokens": 100, "embedding_tokens": 10},
                    "cost_usd": {"total_cost_usd": 0.0000662, "embedding_cost_usd": 0.0000002},
                },
            },
            {
                "query_id": "q2",
                "query": "Q1 paraphrase",
                "intent_id": "i1",
                "category": "paraphrase",
                "should_cache": True,
                "api_response": {
                    "response_text": "Azure Managed Identity uses Entra tokens.",
                    "source": "semantic_cache",
                    "cache_hit": True,
                    "cache_bypassed": False,
                    "matched_metadata": {"intent_id": "i1"},
                    "latency_ms": {"total_ms": 28.0},
                    "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "embedding_tokens": 11},
                    "cost_usd": {"total_cost_usd": 0.00000022, "embedding_cost_usd": 0.00000022},
                },
            },
        ]

        with tempfile.TemporaryDirectory() as out_tmp:
            out_dir = Path(out_tmp)
            summary = evaluate_runs(base_recs, prop_recs)
            self.assertEqual(summary["proposed"]["cache_hit_rate_pct"], 50.0)
            self.assertEqual(summary["proposed"]["avoided_llm_requests"], 1)
            self.assertEqual(summary["proposed"]["incorrect_cache_hit_rate_pct"], 0.0)
            self.assertGreater(summary["proposed"]["estimated_cost_savings_pct"], 45.0)

            json_p, csv_p, md_p = write_comparison_artifacts(summary, out_dir)
            charts = generate_charts(summary, out_dir, cal_report)
            self.assertTrue(json_p.is_file())
            self.assertTrue(csv_p.is_file())
            self.assertTrue(md_p.is_file())
            self.assertEqual(len(charts), 4)
            for cp in charts:
                self.assertTrue(cp.is_file() and cp.stat().st_size > 500)


if __name__ == "__main__":
    unittest.main()
