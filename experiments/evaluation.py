"""Reproducible evaluation, metric calculation, comparison table, and chart generator.

Computes all 10 required CS489 metrics from raw `baseline_results.jsonl` and
`semantic_cache_results.jsonl` logs without hard-coding any numbers:
  1. Average response latency (ms) [Measured]
  2. Median (P50) response latency (ms) [Measured]
  3. P95 response latency (ms) [Measured]
  4. Semantic cache hit rate (%) [Measured]
  5. Number and percentage of avoided LLM requests [Measured]
  6. Input, output, and embedding token consumption [Measured from Azure OpenAI usage]
  7. Estimated LLM API cost (USD) [Calculated from measured tokens * retail pricing]
  8. Estimated net cost savings (USD & %) [Calculated, deducting embedding token cost]
  9. Response quality / correctness (% ground-truth equivalence + token F1 vs baseline) [Measured]
 10. Incorrect cache-hit rate (% false positives among hits & across non-matching queries) [Measured]
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from backend.app.services.metrics_store import compute_percentile
from experiments.http_client import read_jsonl

_WORD_RE = re.compile(r"[a-zA-Z0-9]+")


def compute_token_f1(candidate: str, reference: str) -> float:
    """Compute bag-of-words token overlap F1 (ROUGE-1/SQuAD style) against baseline text."""
    cand_tokens = [w.lower() for w in _WORD_RE.findall(candidate)]
    ref_tokens = [w.lower() for w in _WORD_RE.findall(reference)]
    if not cand_tokens and not ref_tokens:
        return 1.0
    if not cand_tokens or not ref_tokens:
        return 0.0
    common = Counter(cand_tokens) & Counter(ref_tokens)
    num_same = sum(common.values())
    if num_same == 0:
        return 0.0
    precision = num_same / len(cand_tokens)
    recall = num_same / len(ref_tokens)
    return 2.0 * precision * recall / (precision + recall)


def evaluate_runs(
    baseline_records: list[dict[str, Any]],
    proposed_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare matched Approach A (Baseline) and Approach B (Semantic Cache) records."""
    if not baseline_records or not proposed_records:
        raise ValueError("Both baseline_records and proposed_records must be non-empty.")
    if len(baseline_records) != len(proposed_records):
        raise ValueError(
            f"Record count mismatch: baseline={len(baseline_records)} vs proposed={len(proposed_records)}"
        )

    baseline_by_id = {str(r["query_id"]): r for r in baseline_records}

    # --- Approach A (Baseline) aggregations ---
    base_lat = sorted(float(r["api_response"]["latency_ms"]["total_ms"]) for r in baseline_records)
    base_llm_calls = sum(1 for r in baseline_records if r["api_response"]["source"] == "llm")
    base_in_tok = sum(int(r["api_response"]["tokens"]["prompt_tokens"]) for r in baseline_records)
    base_out_tok = sum(int(r["api_response"]["tokens"]["completion_tokens"]) for r in baseline_records)
    base_emb_tok = sum(int(r["api_response"]["tokens"]["embedding_tokens"]) for r in baseline_records)
    base_cost = sum(float(r["api_response"]["cost_usd"]["total_cost_usd"]) for r in baseline_records)

    # --- Approach B (Proposed Semantic Cache) aggregations ---
    total_q = len(proposed_records)
    prop_lat = sorted(float(r["api_response"]["latency_ms"]["total_ms"]) for r in proposed_records)
    hit_lat = sorted(
        float(r["api_response"]["latency_ms"]["total_ms"])
        for r in proposed_records
        if r["api_response"]["cache_hit"]
    )
    miss_lat = sorted(
        float(r["api_response"]["latency_ms"]["total_ms"])
        for r in proposed_records
        if not r["api_response"]["cache_hit"]
    )

    prop_hits = 0
    prop_bypassed = 0
    prop_llm_calls = 0
    correct_responses = 0
    incorrect_cache_hits = 0
    correct_cache_hits = 0
    token_f1_scores: list[float] = []
    hit_token_f1_scores: list[float] = []
    category_stats: dict[str, dict[str, int]] = {}

    for rec in proposed_records:
        qid = str(rec["query_id"])
        cat = str(rec.get("category", "unknown"))
        cat_bucket = category_stats.setdefault(
            cat, {"total": 0, "hits": 0, "correct_hits": 0, "incorrect_hits": 0, "bypassed": 0}
        )
        cat_bucket["total"] += 1

        resp = rec["api_response"]
        is_hit = bool(resp["cache_hit"])
        is_bypass = bool(resp.get("cache_bypassed", False))
        should_cache = bool(rec.get("should_cache", True))

        if is_bypass:
            prop_bypassed += 1
            cat_bucket["bypassed"] += 1

        if resp["source"] == "llm":
            prop_llm_calls += 1

        # Evaluate correctness & incorrect cache-hit rate against ground-truth intent_id
        if is_hit:
            prop_hits += 1
            cat_bucket["hits"] += 1
            matched_meta = resp.get("matched_metadata") or {}
            matched_intent = str(matched_meta.get("intent_id", ""))
            if should_cache and matched_intent == str(rec["intent_id"]):
                correct_cache_hits += 1
                correct_responses += 1
                cat_bucket["correct_hits"] += 1
            else:
                incorrect_cache_hits += 1
                cat_bucket["incorrect_hits"] += 1
        else:
            # Direct fresh LLM call (on miss or safety bypass) satisfies ground-truth equivalence
            correct_responses += 1

        # Compare response text against Baseline LLM response on the identical query_id
        base_rec = baseline_by_id.get(qid)
        if base_rec is not None:
            f1 = compute_token_f1(
                str(resp["response_text"]),
                str(base_rec["api_response"]["response_text"]),
            )
            token_f1_scores.append(f1)
            if is_hit:
                hit_token_f1_scores.append(f1)

    prop_in_tok = sum(int(r["api_response"]["tokens"]["prompt_tokens"]) for r in proposed_records)
    prop_out_tok = sum(int(r["api_response"]["tokens"]["completion_tokens"]) for r in proposed_records)
    prop_emb_tok = sum(int(r["api_response"]["tokens"]["embedding_tokens"]) for r in proposed_records)
    prop_cost = sum(float(r["api_response"]["cost_usd"]["total_cost_usd"]) for r in proposed_records)
    prop_emb_cost = sum(float(r["api_response"]["cost_usd"]["embedding_cost_usd"]) for r in proposed_records)

    avoided_calls = base_llm_calls - prop_llm_calls
    avoided_pct = (avoided_calls / base_llm_calls * 100.0) if base_llm_calls > 0 else 0.0
    hit_rate_pct = (prop_hits / total_q * 100.0) if total_q > 0 else 0.0
    cacheable_q = sum(1 for r in proposed_records if bool(r.get("should_cache", True)))
    cacheable_hit_rate_pct = (prop_hits / cacheable_q * 100.0) if cacheable_q > 0 else 0.0

    cost_savings_usd = base_cost - prop_cost
    cost_savings_pct = (cost_savings_usd / base_cost * 100.0) if base_cost > 0 else 0.0

    incorrect_hit_rate_pct = (incorrect_cache_hits / prop_hits * 100.0) if prop_hits > 0 else 0.0
    false_pos_over_all_pct = (incorrect_cache_hits / total_q * 100.0) if total_q > 0 else 0.0
    correctness_pct = (correct_responses / total_q * 100.0) if total_q > 0 else 0.0
    mean_f1 = (sum(token_f1_scores) / len(token_f1_scores)) if token_f1_scores else 0.0
    hit_mean_f1 = (sum(hit_token_f1_scores) / len(hit_token_f1_scores)) if hit_token_f1_scores else 0.0

    base_mean_ms = sum(base_lat) / len(base_lat)
    prop_mean_ms = sum(prop_lat) / len(prop_lat)
    base_p50_ms = compute_percentile(base_lat, 50.0)
    prop_p50_ms = compute_percentile(prop_lat, 50.0)
    base_p95_ms = compute_percentile(base_lat, 95.0)
    prop_p95_ms = compute_percentile(prop_lat, 95.0)

    latency_reduction_pct = ((base_mean_ms - prop_mean_ms) / base_mean_ms * 100.0) if base_mean_ms > 0 else 0.0

    return {
        "query_count": total_q,
        "cacheable_query_count": cacheable_q,
        "baseline": {
            "mean_latency_ms": round(base_mean_ms, 2),
            "p50_latency_ms": round(base_p50_ms, 2),
            "p95_latency_ms": round(base_p95_ms, 2),
            "cache_hit_rate_pct": 0.0,
            "llm_requests": base_llm_calls,
            "avoided_llm_requests": 0,
            "avoided_llm_requests_pct": 0.0,
            "prompt_tokens": base_in_tok,
            "completion_tokens": base_out_tok,
            "embedding_tokens": base_emb_tok,
            "estimated_api_cost_usd": round(base_cost, 7),
            "estimated_cost_savings_usd": 0.0,
            "estimated_cost_savings_pct": 0.0,
            "semantic_equivalence_accuracy_pct": 100.0,
            "mean_token_f1_vs_baseline": 1.0,
            "incorrect_cache_hit_rate_pct": 0.0,
        },
        "proposed": {
            "mean_latency_ms": round(prop_mean_ms, 2),
            "p50_latency_ms": round(prop_p50_ms, 2),
            "p95_latency_ms": round(prop_p95_ms, 2),
            "hit_only_mean_latency_ms": round(sum(hit_lat) / len(hit_lat), 2) if hit_lat else 0.0,
            "miss_only_mean_latency_ms": round(sum(miss_lat) / len(miss_lat), 2) if miss_lat else 0.0,
            "cache_hits": prop_hits,
            "correct_cache_hits": correct_cache_hits,
            "incorrect_cache_hits": incorrect_cache_hits,
            "cache_bypassed": prop_bypassed,
            "cache_hit_rate_pct": round(hit_rate_pct, 2),
            "cacheable_only_hit_rate_pct": round(cacheable_hit_rate_pct, 2),
            "llm_requests": prop_llm_calls,
            "avoided_llm_requests": avoided_calls,
            "avoided_llm_requests_pct": round(avoided_pct, 2),
            "prompt_tokens": prop_in_tok,
            "completion_tokens": prop_out_tok,
            "embedding_tokens": prop_emb_tok,
            "embedding_cost_usd": round(prop_emb_cost, 7),
            "estimated_api_cost_usd": round(prop_cost, 7),
            "estimated_cost_savings_usd": round(cost_savings_usd, 7),
            "estimated_cost_savings_pct": round(cost_savings_pct, 2),
            "semantic_equivalence_accuracy_pct": round(correctness_pct, 2),
            "mean_token_f1_vs_baseline": round(mean_f1, 4),
            "hit_only_token_f1_vs_baseline": round(hit_mean_f1, 4),
            "incorrect_cache_hit_rate_pct": round(incorrect_hit_rate_pct, 2),
            "false_positive_rate_all_queries_pct": round(false_pos_over_all_pct, 2),
            "mean_latency_reduction_pct": round(latency_reduction_pct, 2),
        },
        "category_breakdown": category_stats,
    }


def build_comparison_rows(summary: dict[str, Any]) -> list[dict[str, str]]:
    """Format the 10 mandatory rubric/methodology metrics into an auditable table."""
    b = summary["baseline"]
    p = summary["proposed"]
    return [
        {
            "Metric #": "1",
            "Evaluation Metric": "Average Response Latency (ms)",
            "Type": "Measured",
            "Approach A (Baseline)": f"{b['mean_latency_ms']:.2f} ms",
            "Approach B (Semantic Cache)": f"{p['mean_latency_ms']:.2f} ms (Hits: {p['hit_only_mean_latency_ms']:.2f} ms)",
            "Delta / Improvement": f"-{p['mean_latency_reduction_pct']:.2f}%",
        },
        {
            "Metric #": "2",
            "Evaluation Metric": "Median (P50) Response Latency (ms)",
            "Type": "Measured",
            "Approach A (Baseline)": f"{b['p50_latency_ms']:.2f} ms",
            "Approach B (Semantic Cache)": f"{p['p50_latency_ms']:.2f} ms",
            "Delta / Improvement": f"{p['p50_latency_ms'] - b['p50_latency_ms']:+.2f} ms",
        },
        {
            "Metric #": "3",
            "Evaluation Metric": "P95 Tail Response Latency (ms)",
            "Type": "Measured",
            "Approach A (Baseline)": f"{b['p95_latency_ms']:.2f} ms",
            "Approach B (Semantic Cache)": f"{p['p95_latency_ms']:.2f} ms",
            "Delta / Improvement": f"{p['p95_latency_ms'] - b['p95_latency_ms']:+.2f} ms",
        },
        {
            "Metric #": "4",
            "Evaluation Metric": "Semantic Cache Hit Rate (%)",
            "Type": "Measured",
            "Approach A (Baseline)": "0.00%",
            "Approach B (Semantic Cache)": f"{p['cache_hit_rate_pct']:.2f}% ({p['cache_hits']}/{summary['query_count']} all; {p['cacheable_only_hit_rate_pct']:.2f}% eligible)",
            "Delta / Improvement": f"+{p['cache_hit_rate_pct']:.2f} pp",
        },
        {
            "Metric #": "5",
            "Evaluation Metric": "Avoided LLM Requests (# and %)",
            "Type": "Measured",
            "Approach A (Baseline)": f"0 / {b['llm_requests']} (0.00%)",
            "Approach B (Semantic Cache)": f"{p['avoided_llm_requests']} / {b['llm_requests']} ({p['avoided_llm_requests_pct']:.2f}%)",
            "Delta / Improvement": f"-{p['avoided_llm_requests_pct']:.2f}% LLM calls",
        },
        {
            "Metric #": "6",
            "Evaluation Metric": "Token Consumption (Input / Output / Embed)",
            "Type": "Measured",
            "Approach A (Baseline)": f"In: {b['prompt_tokens']:,} | Out: {b['completion_tokens']:,} | Emb: 0",
            "Approach B (Semantic Cache)": f"In: {p['prompt_tokens']:,} | Out: {p['completion_tokens']:,} | Emb: {p['embedding_tokens']:,}",
            "Delta / Improvement": f"Saved {(b['prompt_tokens']+b['completion_tokens'])-(p['prompt_tokens']+p['completion_tokens']):,} LLM tokens",
        },
        {
            "Metric #": "7",
            "Evaluation Metric": "Estimated Total API Cost (USD)",
            "Type": "Calculated (Retail Rate)",
            "Approach A (Baseline)": f"${b['estimated_api_cost_usd']:.6f}",
            "Approach B (Semantic Cache)": f"${p['estimated_api_cost_usd']:.6f} (incl. ${p['embedding_cost_usd']:.6f} emb)",
            "Delta / Improvement": f"-${p['estimated_cost_savings_usd']:.6f}",
        },
        {
            "Metric #": "8",
            "Evaluation Metric": "Estimated Net Cost Savings (USD & %)",
            "Type": "Calculated (Net of Embed)",
            "Approach A (Baseline)": "$0.000000 (0.00%)",
            "Approach B (Semantic Cache)": f"${p['estimated_cost_savings_usd']:.6f} ({p['estimated_cost_savings_pct']:.2f}%)",
            "Delta / Improvement": f"{p['estimated_cost_savings_pct']:.2f}% net savings",
        },
        {
            "Metric #": "9",
            "Evaluation Metric": "Response Quality / Equivalence Accuracy",
            "Type": "Measured",
            "Approach A (Baseline)": "100.00% (Token F1: 1.000)",
            "Approach B (Semantic Cache)": f"{p['semantic_equivalence_accuracy_pct']:.2f}% (Overall F1: {p['mean_token_f1_vs_baseline']:.3f}; Hit F1: {p['hit_only_token_f1_vs_baseline']:.3f})",
            "Delta / Improvement": f"{p['semantic_equivalence_accuracy_pct'] - 100.0:+.2f} pp",
        },
        {
            "Metric #": "10",
            "Evaluation Metric": "Incorrect Cache-Hit Rate (False Positives)",
            "Type": "Measured",
            "Approach A (Baseline)": "0.00%",
            "Approach B (Semantic Cache)": f"{p['incorrect_cache_hit_rate_pct']:.2f}% ({p['incorrect_cache_hits']}/{p['cache_hits']} hits; {p['false_positive_rate_all_queries_pct']:.2f}% all)",
            "Delta / Improvement": f"{p['incorrect_cache_hits']} false hits",
        },
    ]


def write_comparison_artifacts(summary: dict[str, Any], out_dir: Path) -> tuple[Path, Path, Path]:
    """Write JSON summary, CSV comparison table, and Markdown analysis report."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = build_comparison_rows(summary)

    json_path = out_dir / "evaluation_summary.json"
    json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    csv_path = out_dir / "comparison_table.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    p = summary["proposed"]
    md_lines = [
        "# Baseline vs. Proposed Semantic Caching — Experimental Evaluation Report",
        "",
        f"- **Evaluated Workload Size:** `{summary['query_count']}` held-out test queries (`{summary['cacheable_query_count']}` cache-eligible, `{summary['query_count'] - summary['cacheable_query_count']}` non-cacheable guardrail tests)",
        "- **Distinction of Measured vs. Calculated Values:** Latencies, cache hits, false positives, and token counts are **directly measured** from API responses. Dollar amounts are **calculated** from measured token counts multiplied by verified Microsoft Azure OpenAI retail pricing.",
        "",
        "## 1. Ten-Metric Head-to-Head Comparison Table",
        "",
        "| # | Evaluation Metric | Type | Approach A (Baseline) | Approach B (Semantic Cache) | Delta / Improvement |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        md_lines.append(
            f"| {r['Metric #']} | {r['Evaluation Metric']} | {r['Type']} | {r['Approach A (Baseline)']} | {r['Approach B (Semantic Cache)']} | {r['Delta / Improvement']} |"
        )

    md_lines.extend(
        [
            "",
            "## 2. Breakdown by Query Category",
            "",
            "| Query Category | Total | Cache Hits | Correct Hits | Incorrect Hits (False Positives) | Guardrail Bypassed |",
            "|---|---|---|---|---|---|",
        ]
    )
    for cat, stats in summary["category_breakdown"].items():
        md_lines.append(
            f"| `{cat}` | {stats['total']} | {stats['hits']} | {stats['correct_hits']} | {stats['incorrect_hits']} | {stats['bypassed']} |"
        )

    md_lines.extend(
        [
            "",
            "## 3. Honest Discussion of Trade-Offs and Limitations",
            "",
            f"1. **Cache-Miss Overhead Penalty:** On cache misses, Approach B incurs an extra embedding generation and vector search step (`miss_only_mean_latency_ms = {p['miss_only_mean_latency_ms']:.2f} ms`), so workloads consisting purely of unique one-off prompts pay a minor latency and embedding-token overhead (`${p['embedding_cost_usd']:.6f}` total across all queries).",
            "2. **Threshold Precision-Recall Trade-Off:** Raising the cosine similarity threshold $\\tau^*$ eliminates false-positive matches on hard-negative near-misses (*same topic, different question*) at the cost of missing heavily reworded paraphrases. Lowering $\\tau^*$ boosts hit rate but increases semantic drift risk.",
            "3. **Cold-Start Warmup:** As noted in `vCache` (Schroeder et al., 2025), hit rate begins at `0%` on an empty cache and climbs only after canonical intents populate the vector index.",
            "4. **Single-Turn Scope:** Following current production semantic caches, lookups operate on standalone queries scoped by `(tenant_id, scope, model, prompt_version)` rather than deep multi-turn conversational state.",
            "",
        ]
    )

    md_path = out_dir / "comparison_report.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, csv_path, md_path


def generate_charts(
    summary: dict[str, Any],
    out_dir: Path,
    calibration_report: dict[str, Any] | None = None,
) -> list[Path]:
    """Generate 4 comparison charts using Matplotlib (or Pillow fallback if Matplotlib absent)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # noqa: F401

        return _generate_charts_matplotlib(summary, out_dir, calibration_report)
    except ImportError:
        return _generate_charts_pillow(summary, out_dir)


def _generate_charts_matplotlib(
    summary: dict[str, Any],
    out_dir: Path,
    calibration_report: dict[str, Any] | None,
) -> list[Path]:
    import matplotlib.pyplot as plt

    b = summary["baseline"]
    p = summary["proposed"]
    paths: list[Path] = []

    # 1. Latency Comparison Chart (Mean, Median P50, P95, and Hit-only)
    fig, ax = plt.subplots(figsize=(8.5, 5.0), dpi=160)
    labels = ["Mean Latency", "Median (P50)", "Tail (P95)"]
    base_vals = [b["mean_latency_ms"], b["p50_latency_ms"], b["p95_latency_ms"]]
    prop_vals = [p["mean_latency_ms"], p["p50_latency_ms"], p["p95_latency_ms"]]
    x = [0, 1, 2]
    width = 0.35
    bars1 = ax.bar([i - width / 2 for i in x], base_vals, width, label="Approach A: Direct LLM Baseline", color="#4C72B0")
    bars2 = ax.bar([i + width / 2 for i in x], prop_vals, width, label="Approach B: Semantic Cache", color="#55A868")
    ax.set_ylabel("Response Latency (ms)")
    ax.set_title("End-to-End Response Latency: Baseline vs. Semantic Cache")
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.legend()
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    for bar in list(bars1) + list(bars2):
        h = bar.get_height()
        ax.annotate(f"{h:.1f}", xy=(bar.get_x() + bar.get_width() / 2, h), xytext=(0, 3), textcoords="offset points", ha="center", fontsize=8.5)
    fig.tight_layout()
    p1 = out_dir / "latency_comparison.png"
    fig.savefig(p1)
    plt.close(fig)
    paths.append(p1)

    # 2. API Call Reduction & Traffic Disposition Chart
    fig, ax = plt.subplots(figsize=(7.5, 5.0), dpi=160)
    categories = ["Approach A\n(Baseline)", "Approach B\n(Semantic Cache)"]
    llm_calls = [b["llm_requests"], p["llm_requests"]]
    avoided = [0, p["avoided_llm_requests"]]
    ax.bar(categories, llm_calls, width=0.45, label="Executed Azure OpenAI Chat Calls", color="#C44E52")
    ax.bar(categories, avoided, width=0.45, bottom=llm_calls, label="Avoided Calls (Semantic Cache Hits)", color="#55A868")
    ax.set_ylabel("Number of Queries")
    ax.set_title(f"LLM API Call Reduction (Hit Rate: {p['cache_hit_rate_pct']:.1f}%)")
    ax.legend()
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    p2 = out_dir / "api_calls_and_hit_rate.png"
    fig.savefig(p2)
    plt.close(fig)
    paths.append(p2)

    # 3. Estimated API Cost Comparison Chart (USD)
    fig, ax = plt.subplots(figsize=(7.5, 5.0), dpi=160)
    costs = [b["estimated_api_cost_usd"] * 1000.0, p["estimated_api_cost_usd"] * 1000.0]
    bars = ax.bar(
        ["Baseline Total Cost", "Semantic Cache Net Cost\n(LLM Misses + All Embeddings)"],
        costs,
        width=0.45,
        color=["#4C72B0", "#55A868"],
    )
    ax.set_ylabel("Estimated Cost (milli-USD / $0.001)")
    ax.set_title(f"Estimated Azure OpenAI Cost Savings ({p['estimated_cost_savings_pct']:.1f}% Net Reduction)")
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    for bar in bars:
        h = bar.get_height()
        ax.annotate(f"${h/1000.0:.6f}", xy=(bar.get_x() + bar.get_width() / 2, h), xytext=(0, 4), textcoords="offset points", ha="center", fontsize=9)
    fig.tight_layout()
    p3 = out_dir / "cost_savings_comparison.png"
    fig.savefig(p3)
    plt.close(fig)
    paths.append(p3)

    # 4. Quality & Error Rate / Threshold Calibration Chart
    fig, ax = plt.subplots(figsize=(8.5, 5.0), dpi=160)
    if calibration_report and calibration_report.get("sweep"):
        sweep = calibration_report["sweep"]
        taus = [r["threshold"] for r in sweep]
        hit_rates = [r["hit_rate"] * 100.0 for r in sweep]
        err_rates = [r["incorrect_cache_hit_rate"] * 100.0 for r in sweep]
        ax.plot(taus, hit_rates, marker="o", markersize=3.5, label="Validation Cache Hit Rate (%)", color="#4C72B0")
        ax.plot(taus, err_rates, marker="s", markersize=3.5, label="Validation Incorrect Hit Rate (%)", color="#C44E52")
        sel_tau = calibration_report["selected_threshold"]
        ax.axvline(sel_tau, color="#55A868", linestyle="--", label=f"Selected tau* = {sel_tau:.2f}")
        ax.set_xlabel("Cosine Similarity Threshold (tau)")
        ax.set_ylabel("Percentage (%)")
        ax.set_title("Validation Threshold Calibration & Held-Out Quality Trade-Off")
        ax.legend()
        ax.grid(True, linestyle="--", alpha=0.4)
    else:
        metrics_lbl = ["Semantic Equivalence\nAccuracy (%)", "Token Overlap F1\nvs. Baseline (x100)", "Incorrect Cache-Hit\nRate (%)"]
        vals = [
            p["semantic_equivalence_accuracy_pct"],
            p["mean_token_f1_vs_baseline"] * 100.0,
            p["incorrect_cache_hit_rate_pct"],
        ]
        bars = ax.bar(metrics_lbl, vals, width=0.45, color=["#55A868", "#4C72B0", "#C44E52"])
        ax.set_ylim(0, 110)
        ax.set_ylabel("Percentage (%)")
        ax.set_title("Response Quality & False-Positive Cache Error Audit")
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        for bar in bars:
            h = bar.get_height()
            ax.annotate(f"{h:.2f}%", xy=(bar.get_x() + bar.get_width() / 2, h), xytext=(0, 3), textcoords="offset points", ha="center", fontsize=9)
    fig.tight_layout()
    p4 = out_dir / "quality_and_error_analysis.png"
    fig.savefig(p4)
    plt.close(fig)
    paths.append(p4)
    return paths


def _generate_charts_pillow(summary: dict[str, Any], out_dir: Path) -> list[Path]:
    """Clean pure-Pillow bar-chart fallback when Matplotlib is not installed locally."""
    from PIL import Image, ImageDraw

    def draw_bar_chart(filename: str, title: str, series: list[tuple[str, float, str]], unit: str) -> Path:
        w, h = 900, 520
        img = Image.new("RGB", (w, h), "#FFFFFF")
        draw = ImageDraw.Draw(img)
        draw.text((40, 24), title, fill="#1F2937")
        margin_left, margin_bottom, top_y = 90, 80, 80
        plot_h = h - top_y - margin_bottom
        max_val = max([v for _, v, _ in series] + [1e-9]) * 1.18
        draw.line([(margin_left, top_y), (margin_left, h - margin_bottom), (w - 40, h - margin_bottom)], fill="#374151", width=2)

        slot_w = (w - margin_left - 60) / max(1, len(series))
        bar_w = min(110.0, slot_w * 0.55)
        for idx, (label, val, color) in enumerate(series):
            cx = margin_left + slot_w * (idx + 0.5)
            bh = (val / max_val) * plot_h
            x0 = cx - bar_w / 2
            y0 = (h - margin_bottom) - bh
            x1 = cx + bar_w / 2
            y1 = h - margin_bottom
            draw.rectangle([x0, y0, x1, y1], fill=color, outline="#1F2937")
            draw.text((x0, max(50, y0 - 20)), f"{val:.4g}{unit}", fill="#111827")
            draw.text((x0, y1 + 14), label, fill="#374151")

        out_path = out_dir / filename
        img.save(out_path, format="PNG")
        return out_path

    b = summary["baseline"]
    p = summary["proposed"]
    return [
        draw_bar_chart(
            "latency_comparison.png",
            "Response Latency Comparison (ms): Baseline vs. Semantic Cache",
            [
                ("Base Mean", b["mean_latency_ms"], "#4C72B0"),
                ("Cache Mean", p["mean_latency_ms"], "#55A868"),
                ("Base P50", b["p50_latency_ms"], "#4C72B0"),
                ("Cache P50", p["p50_latency_ms"], "#55A868"),
                ("Base P95", b["p95_latency_ms"], "#4C72B0"),
                ("Cache P95", p["p95_latency_ms"], "#55A868"),
            ],
            " ms",
        ),
        draw_bar_chart(
            "api_calls_and_hit_rate.png",
            "LLM Requests Executed vs. Avoided via Semantic Cache",
            [
                ("Baseline LLM Calls", float(b["llm_requests"]), "#C44E52"),
                ("Proposed LLM Calls", float(p["llm_requests"]), "#DD8452"),
                ("Avoided (Cache Hits)", float(p["avoided_llm_requests"]), "#55A868"),
            ],
            "",
        ),
        draw_bar_chart(
            "cost_savings_comparison.png",
            "Estimated Azure OpenAI Cost (milli-USD)",
            [
                ("Baseline Cost", b["estimated_api_cost_usd"] * 1000.0, "#4C72B0"),
                ("Proposed Net Cost", p["estimated_api_cost_usd"] * 1000.0, "#55A868"),
                ("Net Cost Saved", p["estimated_cost_savings_usd"] * 1000.0, "#8172B3"),
            ],
            " m$",
        ),
        draw_bar_chart(
            "quality_and_error_analysis.png",
            "Response Quality Accuracy & Incorrect Cache-Hit Rate (%)",
            [
                ("Equivalence Acc", p["semantic_equivalence_accuracy_pct"], "#55A868"),
                ("Token F1 (x100)", p["mean_token_f1_vs_baseline"] * 100.0, "#4C72B0"),
                ("Incorrect Hit Rate", p["incorrect_cache_hit_rate_pct"], "#C44E52"),
            ],
            "%",
        ),
    ]


async def upload_results_to_blob(files: list[Path], run_prefix: str = "latest") -> list[str]:
    """Upload evaluation tables, raw JSONLs, and PNG charts directly to Azure Blob `results/`."""
    from backend.app.config import get_settings
    from backend.app.services.storage_service import BlobStorageService

    settings = get_settings()
    storage = BlobStorageService(settings)
    if not storage.is_configured:
        raise RuntimeError("AZURE_STORAGE_ACCOUNT_URL must be set to upload results to Blob Storage.")

    uploaded_urls: list[str] = []
    try:
        for file_path in files:
            if not file_path.is_file():
                continue
            ext = file_path.suffix.lower()
            ctype = {
                ".json": "application/json",
                ".jsonl": "application/x-ndjson",
                ".csv": "text/csv",
                ".md": "text/markdown; charset=utf-8",
                ".png": "image/png",
            }.get(ext, "application/octet-stream")
            url = await storage.upload_bytes(
                container_name=settings.azure_storage_container_results,
                blob_name=f"{run_prefix}/{file_path.name}",
                data=file_path.read_bytes(),
                content_type=ctype,
            )
            uploaded_urls.append(url)
    finally:
        await storage.close()
    return uploaded_urls


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate comparison tables and charts from benchmark JSONL outputs.")
    parser.add_argument("--baseline", default="experiments/results/baseline_results.jsonl")
    parser.add_argument("--proposed", default="experiments/results/semantic_cache_results.jsonl")
    parser.add_argument("--calibration", default="experiments/results/calibration_report.json")
    parser.add_argument("--output-dir", default="experiments/results")
    parser.add_argument("--upload-to-blob", action="store_true", help="Upload generated tables & charts directly to Azure Blob Storage")
    args = parser.parse_args()

    base_recs = read_jsonl(Path(args.baseline))
    prop_recs = read_jsonl(Path(args.proposed))
    cal_path = Path(args.calibration)
    cal_report = json.loads(cal_path.read_text(encoding="utf-8")) if cal_path.is_file() else None

    out_dir = Path(args.output_dir)
    summary = evaluate_runs(base_recs, prop_recs)
    json_p, csv_p, md_p = write_comparison_artifacts(summary, out_dir)
    chart_paths = generate_charts(summary, out_dir, cal_report)

    print(f"Wrote summary JSON -> {json_p}")
    print(f"Wrote comparison CSV -> {csv_p}")
    print(f"Wrote Markdown report -> {md_p}")
    for cp in chart_paths:
        print(f"Generated chart -> {cp}")

    if args.upload_to_blob:
        all_files = [Path(args.baseline), Path(args.proposed), json_p, csv_p, md_p, *chart_paths]
        if cal_path.is_file():
            all_files.append(cal_path)
        urls = asyncio.run(upload_results_to_blob(all_files))
        print(f"Uploaded {len(urls)} artifacts to Azure Blob Storage `results/` container.")


if __name__ == "__main__":
    main()
