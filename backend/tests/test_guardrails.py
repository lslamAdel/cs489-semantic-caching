"""Unit tests for semantic-cache safety guardrails, PII redaction, and scope isolation."""

from __future__ import annotations

import unittest

from backend.app.cache.base import build_scope_key
from backend.app.services.guardrails import (
    evaluate_cache_eligibility,
    redact_sensitive_for_logs,
)


class TestGuardrailsAndIsolation(unittest.TestCase):
    def test_standard_technical_query_is_cache_eligible(self) -> None:
        decision = evaluate_cache_eligibility(
            "How do Azure Managed Identities authenticate to Azure Blob Storage?"
        )
        self.assertTrue(decision.allow_cache)
        self.assertIsNone(decision.bypass_reason)

    def test_time_sensitive_queries_bypass_cache(self) -> None:
        time_queries = [
            "What is the exact current time in Cairo right now?",
            "What is today's stock price of Microsoft?",
            "Give me the latest breaking news headlines.",
        ]
        for q in time_queries:
            decision = evaluate_cache_eligibility(q)
            self.assertFalse(decision.allow_cache, msg=f"Expected bypass for: {q}")
            self.assertEqual(decision.bypass_reason, "time_sensitive_query")

    def test_pii_and_credentials_bypass_cache(self) -> None:
        sensitive_queries = [
            "Check quota for user shahd.dardir@university.edu please.",
            "Why is my secret key sk-live-AbCdEfGhIjKlMnOpQrStUvWxYz1234 failing?",
            "Audit patient record 123-45-6789.",
            "Verify charge on card 4532 0151 1283 0366.",
        ]
        for q in sensitive_queries:
            decision = evaluate_cache_eligibility(q)
            self.assertFalse(decision.allow_cache, msg=f"Expected PII bypass for: {q}")
            self.assertEqual(decision.bypass_reason, "sensitive_or_pii_detected")

    def test_log_redaction_strips_secrets_and_emails(self) -> None:
        raw = "Contact omar@campus.edu with token sk-proj-1234567890abcdefghij or SSN 123-45-6789"
        redacted = redact_sensitive_for_logs(raw)
        self.assertNotIn("omar@campus.edu", redacted)
        self.assertNotIn("sk-proj-1234567890abcdefghij", redacted)
        self.assertNotIn("123-45-6789", redacted)
        self.assertIn("[REDACTED_EMAIL]", redacted)
        self.assertIn("[REDACTED_SECRET]", redacted)
        self.assertIn("[REDACTED_SSN]", redacted)

    def test_composite_scope_key_prevents_cross_tenant_and_version_leakage(self) -> None:
        base_kwargs = {
            "scope": "shared",
            "user_id": None,
            "model_deployment": "gpt-4o-mini",
            "embedding_deployment": "text-embedding-3-small",
            "prompt_version": "v1.0",
            "system_prompt": "Helpful assistant.",
        }
        tenant_a = build_scope_key(tenant_id="tenant_alpha", **base_kwargs)
        tenant_b = build_scope_key(tenant_id="tenant_beta", **base_kwargs)
        self.assertNotEqual(tenant_a, tenant_b)

        upgraded_prompt = build_scope_key(
            tenant_id="tenant_alpha",
            **{**base_kwargs, "prompt_version": "v2.0"},
        )
        self.assertNotEqual(tenant_a, upgraded_prompt)

    def test_user_private_scope_requires_and_isolates_user_id(self) -> None:
        with self.assertRaises(ValueError):
            build_scope_key(
                tenant_id="org1",
                scope="user_private",
                user_id=None,
                model_deployment="gpt-4o-mini",
                embedding_deployment="text-embedding-3-small",
                prompt_version="v1.0",
                system_prompt="Sys",
            )

        u1 = build_scope_key(
            tenant_id="org1",
            scope="user_private",
            user_id="user_1",
            model_deployment="gpt-4o-mini",
            embedding_deployment="text-embedding-3-small",
            prompt_version="v1.0",
            system_prompt="Sys",
        )
        u2 = build_scope_key(
            tenant_id="org1",
            scope="user_private",
            user_id="user_2",
            model_deployment="gpt-4o-mini",
            embedding_deployment="text-embedding-3-small",
            prompt_version="v1.0",
            system_prompt="Sys",
        )
        self.assertNotEqual(u1, u2)


if __name__ == "__main__":
    unittest.main()
