"""Safety guardrails for semantic caching and log redaction.

Addresses Section 7 semantic-cache security risks:
- Prevents caching or serving stale answers for time-sensitive / real-time queries.
- Prevents caching prompts containing PII, credentials, or confidential user tokens.
- Redacts sensitive patterns before writing telemetry logs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Time-sensitive query patterns that should never return stale cached responses
_TIME_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(current|exact)\s+(time|date|day|temperature|weather|price)\b", re.IGNORECASE),
    re.compile(r"\b(right\s+now|as\s+of\s+today|at\s+this\s+moment)\b", re.IGNORECASE),
    re.compile(r"\b(today'?s|live|real[\-\s]?time)\s+(weather|stock|price|score|news|exchange\s+rate|traffic)\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+(time|day|date)\s+is\s+it\b", re.IGNORECASE),
    re.compile(r"\b(latest|breaking)\s+(news|headlines|outage|incident)\b", re.IGNORECASE),
    re.compile(r"\bstock\s+price\s+of\b", re.IGNORECASE),
)

# PII and credential patterns that must never enter a shared semantic cache or plaintext logs
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CREDIT_CARD_RE = re.compile(r"\b(?:\d[ \-]*?){13,19}\b")
_SECRET_TOKEN_RE = re.compile(
    r"\b(sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|Bearer\s+[A-Za-z0-9\-._~+/]+=*)\b",
    re.IGNORECASE,
)
_CONFIDENTIAL_PHRASE_RE = re.compile(
    r"\b(my\s+password|my\s+api\s+key|my\s+secret\s+key|my\s+social\s+security|my\s+credit\s+card|my\s+bank\s+account|patient\s+record)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class GuardrailDecision:
    """Result of evaluating whether a query may read/write the semantic cache."""

    allow_cache: bool
    bypass_reason: str | None = None


def evaluate_cache_eligibility(
    query: str,
    *,
    explicit_bypass: bool = False,
    enable_time_sensitive_bypass: bool = True,
    enable_pii_bypass: bool = True,
) -> GuardrailDecision:
    """Determine if a query is safe and appropriate for semantic caching."""
    if explicit_bypass:
        return GuardrailDecision(allow_cache=False, bypass_reason="client_requested_bypass")

    if enable_pii_bypass and (
        _EMAIL_RE.search(query)
        or _SSN_RE.search(query)
        or _SECRET_TOKEN_RE.search(query)
        or _CONFIDENTIAL_PHRASE_RE.search(query)
        or _looks_like_payment_card(query)
    ):
        return GuardrailDecision(allow_cache=False, bypass_reason="sensitive_or_pii_detected")

    if enable_time_sensitive_bypass:
        for pattern in _TIME_SENSITIVE_PATTERNS:
            if pattern.search(query):
                return GuardrailDecision(allow_cache=False, bypass_reason="time_sensitive_query")

    return GuardrailDecision(allow_cache=True, bypass_reason=None)


def _looks_like_payment_card(text: str) -> bool:
    """Check 13-19 digit sequences using Luhn checksum to avoid false triggers on normal IDs."""
    for match in _CREDIT_CARD_RE.finditer(text):
        digits = [int(ch) for ch in match.group(0) if ch.isdigit()]
        if 13 <= len(digits) <= 19 and _passes_luhn(digits):
            return True
    return False


def _passes_luhn(digits: list[int]) -> bool:
    checksum = 0
    parity = len(digits) % 2
    for idx, digit in enumerate(digits):
        val = digit
        if idx % 2 == parity:
            val *= 2
            if val > 9:
                val -= 9
        checksum += val
    return checksum % 10 == 0 and sum(digits) > 0


def redact_sensitive_for_logs(text: str, max_len: int = 240) -> str:
    """Redact emails, tokens, SSNs, and card numbers before emitting telemetry logs."""
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    redacted = _SSN_RE.sub("[REDACTED_SSN]", redacted)
    redacted = _SECRET_TOKEN_RE.sub("[REDACTED_SECRET]", redacted)
    redacted = _CREDIT_CARD_RE.sub("[REDACTED_DIGITS]", redacted)
    if len(redacted) > max_len:
        return redacted[:max_len] + "...[truncated]"
    return redacted
