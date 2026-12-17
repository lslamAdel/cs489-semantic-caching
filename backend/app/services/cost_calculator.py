"""Transparent USD API cost calculator using verified Azure OpenAI retail token rates.

Distinguishes measured token counts (returned directly by Azure OpenAI responses)
from calculated USD cost estimates (tokens * retail rate / 1,000,000).
"""

from __future__ import annotations

from backend.app.config import Settings
from backend.app.models.schemas import CostBreakdownUsd, TokenUsage


class CostCalculator:
    """Calculates per-query and aggregate API costs from measured token usage."""

    def __init__(self, settings: Settings) -> None:
        self._input_per_token = settings.price_chat_input_per_1m / 1_000_000.0
        self._output_per_token = settings.price_chat_output_per_1m / 1_000_000.0
        self._embedding_per_token = settings.price_embedding_per_1m / 1_000_000.0

    def compute_query_cost(
        self,
        tokens: TokenUsage,
        *,
        cache_hit: bool = False,
        avoided_prompt_tokens: int = 0,
        avoided_completion_tokens: int = 0,
    ) -> CostBreakdownUsd:
        """Compute exact USD cost incurred by this request and estimated cost avoided on hit."""
        emb_cost = tokens.embedding_tokens * self._embedding_per_token
        in_cost = tokens.prompt_tokens * self._input_per_token
        out_cost = tokens.completion_tokens * self._output_per_token
        total_cost = emb_cost + in_cost + out_cost

        avoided_cost = 0.0
        if cache_hit:
            gross_avoided = (
                avoided_prompt_tokens * self._input_per_token
                + avoided_completion_tokens * self._output_per_token
            )
            # Net savings on this hit = avoided LLM generation cost minus embedding lookup cost paid
            avoided_cost = max(0.0, gross_avoided - emb_cost)

        return CostBreakdownUsd(
            embedding_cost_usd=round(emb_cost, 9),
            llm_input_cost_usd=round(in_cost, 9),
            llm_output_cost_usd=round(out_cost, 9),
            total_cost_usd=round(total_cost, 9),
            estimated_avoided_llm_cost_usd=round(avoided_cost, 9),
        )
