"""Deeper statistical analysis of benchmark runs for the Phase 2 report.

Reads one or more benchmark output directories (each holding `baseline_results.jsonl` and
`semantic_cache_results.jsonl`, as written by `experiments.benchmark`) and reports what the
headline comparison table does not:

* Hit vs. miss vs. bypass latency, and the per-miss overhead the cache adds (embedding + lookup + write).
* Break-even hit rates: the hit rate above which the cache reduces mean latency, and mean cost.
* Paired bootstrap 95% confidence intervals for the latency and cost reductions.
* An exact (Clopper-Pearson) one-sided 95% upper bound on the incorrect-hit rate, even when 0 errors are seen.
* A per-category breakdown (exact repeat, paraphrase, hard negative, ...).
* Optional: the request rate at which token savings pay for the cache's own infrastructure.
* A threshold-sweep chart (`calibration_sweep.png`) from `calibration_report.json`.
* A "when the cache pays off" chart (`breakeven_hit_rate.png`): latency and cost vs. hit rate, modelled
  from the run's measured averages, with the measured hit rate and the latency break-even marked.
* When several runs are given (e.g. no-cache vs. static tau=0.86 vs. calibrated tau*), a side-by-side table,
  plus mean +/- std across repeated runs that used the same threshold.

Usage:
    python3 -m experiments.analyze_results \
        --run calibrated=experiments/results \
        --run static_0.86=experiments/results/static_tau086 \
        --cache-infra-usd-per-hour 0.05 \
        --out experiments/results/analysis.md
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from pathlib import Path
from typing import Any

DEMO_MARGIN = 0.02  # set from --demo-margin; a fresh demo tenant reproduces the measured score almost exactly

CATEGORY_ORDER = [
    "canonical_seed",
    "exact_repeat",
    "paraphrase",
    "hard_negative_near_miss",
    "unrelated",
    "non_cacheable",
]


# ----------------------------------------------------------------------------- helpers
def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else float("nan")


def _binom_cdf(k: int, n: int, p: float) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def clopper_pearson_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """One-sided exact upper bound: largest p with P(X <= k | n, p) >= alpha."""
    if n == 0:
        return float("nan")
    if k >= n:
        return 1.0
    lo, hi = k / n, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if _binom_cdf(k, n, mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def _paired_bootstrap_reduction(base: list[float], prop: list[float], iters: int = 5000,
                                seed: int = 489) -> tuple[float, float, float]:
    """Point estimate and 95% CI of (1 - sum(prop)/sum(base)) * 100 over paired queries."""
    n = len(base)
    rng = random.Random(seed)
    point = (1 - sum(prop) / sum(base)) * 100.0
    samples = []
    for _ in range(iters):
        idx = [rng.randrange(n) for _ in range(n)]
        b = sum(base[i] for i in idx)
        p = sum(prop[i] for i in idx)
        if b > 0:
            samples.append((1 - p / b) * 100.0)
    samples.sort()
    return point, _pct(samples, 2.5), _pct(samples, 97.5)


def _fmt(x: float, digits: int = 1, suffix: str = "") -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    return f"{x:,.{digits}f}{suffix}"


# ----------------------------------------------------------------------------- per-run analysis
def analyze_run(name: str, run_dir: Path, infra_usd_per_hour: float | None) -> dict[str, Any]:
    base = _read_jsonl(run_dir / "baseline_results.jsonl")
    prop = _read_jsonl(run_dir / "semantic_cache_results.jsonl")
    base_by_id = {str(r["query_id"]): r for r in base}
    paired = [(base_by_id[str(r["query_id"])], r) for r in prop if str(r["query_id"]) in base_by_id]
    if not paired:
        raise ValueError(f"{run_dir}: no matching query_ids between baseline and semantic-cache records")

    def resp(r: dict[str, Any]) -> dict[str, Any]:
        return r["api_response"]

    def total_ms(r: dict[str, Any]) -> float:
        return float(resp(r)["latency_ms"]["total_ms"])

    def cost(r: dict[str, Any]) -> float:
        return float(resp(r)["cost_usd"]["total_cost_usd"])

    hits = [p for _, p in paired if resp(p)["cache_hit"]]
    bypass = [p for _, p in paired if resp(p).get("cache_bypassed")]
    misses = [p for _, p in paired if not resp(p)["cache_hit"] and not resp(p).get("cache_bypassed")]

    incorrect = 0
    for p in hits:
        matched = str((resp(p).get("matched_metadata") or {}).get("intent_id", ""))
        if not (p.get("should_cache", True) and matched == str(p["intent_id"])):
            incorrect += 1

    def overhead_ms(r: dict[str, Any]) -> float:
        lat = resp(r)["latency_ms"]
        return sum(float(lat.get(k) or 0.0) for k in ("guardrail_ms", "embedding_ms", "cache_lookup_ms", "cache_write_ms"))

    base_lat = [total_ms(b) for b, _ in paired]
    prop_lat = [total_ms(p) for _, p in paired]
    base_cost = [cost(b) for b, _ in paired]
    prop_cost = [cost(p) for _, p in paired]

    mean_llm_ms = _mean(base_lat)
    mean_hit_ms = _mean([total_ms(p) for p in hits])
    miss_overhead_ms = _mean([overhead_ms(p) for p in misses])
    # Cache lowers mean latency once h*(L - H) > (1 - h)*O  ->  h* = O / (L - H + O)
    be_latency = (
        miss_overhead_ms / (mean_llm_ms - mean_hit_ms + miss_overhead_ms)
        if hits and misses and (mean_llm_ms - mean_hit_ms + miss_overhead_ms) > 0
        else float("nan")
    )

    n = len(paired)
    emb_cost_per_req = _mean([float(resp(p)["cost_usd"]["embedding_cost_usd"]) for _, p in paired if not resp(p).get("cache_bypassed")])
    llm_cost_per_base_req = _mean(base_cost)
    be_cost = emb_cost_per_req / llm_cost_per_base_req if llm_cost_per_base_req > 0 else float("nan")
    savings_per_req = (sum(base_cost) - sum(prop_cost)) / n

    lat_red = _paired_bootstrap_reduction(base_lat, prop_lat)
    cost_red = _paired_bootstrap_reduction(base_cost, prop_cost)

    categories: dict[str, dict[str, Any]] = {}
    for b, p in paired:
        cat = str(p.get("category", "unknown"))
        c = categories.setdefault(cat, {"n": 0, "hits": 0, "incorrect": 0, "bypassed": 0, "base_ms": [], "prop_ms": []})
        c["n"] += 1
        c["base_ms"].append(total_ms(b))
        c["prop_ms"].append(total_ms(p))
        if resp(p).get("cache_bypassed"):
            c["bypassed"] += 1
        if resp(p)["cache_hit"]:
            c["hits"] += 1
            matched = str((resp(p).get("matched_metadata") or {}).get("intent_id", ""))
            if not (p.get("should_cache", True) and matched == str(p["intent_id"])):
                c["incorrect"] += 1

    hard_negs = sorted(
        (
            {
                "query_id": p["query_id"],
                "query": p["query"],
                "similarity": float(resp(p).get("similarity_score") or 0.0),
                "hit": bool(resp(p)["cache_hit"]),
            }
            for _, p in paired
            if p.get("category") == "hard_negative_near_miss" and resp(p).get("similarity_score") is not None
        ),
        key=lambda x: -x["similarity"],
    )
    paraphrase_hits = sorted(
        (float(resp(p).get("similarity_score") or 0.0) for _, p in paired
         if p.get("category") == "paraphrase" and resp(p)["cache_hit"]),
    )

    # Live-demo candidates: the clearest correct paraphrase hit and the clearest correct hard-negative miss,
    # each with the seed question that must be sent first (pairs come from the dataset's `source` field).
    seed_by_source: dict[str, str] = {}
    for _, p in paired:
        src = str(p.get("source", ""))
        if p.get("category") == "canonical_seed" and "idx=" in src:
            seed_by_source[src.split("idx=")[1].split()[0]] = p["query"]

    def _seed_for(p: dict[str, Any]) -> str | None:
        src = str(p.get("source", ""))
        return seed_by_source.get(src.split("idx=")[1].split()[0]) if "idx=" in src else None

    run_taus = [float(resp(p)["threshold_used"]) for _, p in paired if resp(p).get("threshold_used") is not None]
    run_tau = run_taus[0] if run_taus else None
    margin = DEMO_MARGIN  # keep live-demo examples clear of tau so they behave the same on stage

    def sim(p: dict[str, Any]) -> float:
        return float(resp(p).get("similarity_score") or 0.0)

    correct_hits = [
        p for _, p in paired
        if p.get("category") == "paraphrase" and resp(p)["cache_hit"]
        and str((resp(p).get("matched_metadata") or {}).get("intent_id", "")) == str(p["intent_id"])
        and _seed_for(p)
    ]
    clean_misses = [
        p for _, p in paired
        if p.get("category") == "hard_negative_near_miss" and not resp(p)["cache_hit"]
        and resp(p).get("similarity_score") is not None and _seed_for(p)
    ]
    if run_tau is not None:
        safe_hits = [p for p in correct_hits if sim(p) >= run_tau + margin]
        safe_misses = [p for p in clean_misses if sim(p) <= run_tau - margin]
    else:
        safe_hits, safe_misses = correct_hits, clean_misses
    # Most convincing yet safe: the least-similar paraphrase that still hits with margin,
    # and the most-similar near-miss that still misses with margin.
    demo_hit = min(safe_hits, key=sim, default=max(correct_hits, key=sim, default=None))
    demo_neg = max(safe_misses, key=sim, default=min(clean_misses, key=sim, default=None))
    demo = {
        "paraphrase_seed": _seed_for(demo_hit) if demo_hit else None,
        "paraphrase": demo_hit["query"] if demo_hit else None,
        "paraphrase_similarity": float(resp(demo_hit).get("similarity_score") or 0) if demo_hit else None,
        "hard_negative_seed": _seed_for(demo_neg) if demo_neg else None,
        "hard_negative": demo_neg["query"] if demo_neg else None,
        "hard_negative_similarity": float(resp(demo_neg).get("similarity_score") or 0) if demo_neg else None,
    }

    thresholds = {resp(p).get("threshold_used") for _, p in paired if resp(p).get("threshold_used") is not None}
    infra_be_rph = (infra_usd_per_hour / savings_per_req) if infra_usd_per_hour and savings_per_req > 0 else None

    return {
        "name": name,
        "dir": str(run_dir),
        "threshold": thresholds.pop() if len(thresholds) == 1 else (sorted(thresholds) if thresholds else None),
        "n": n,
        "hits": len(hits),
        "misses": len(misses),
        "bypassed": len(bypass),
        "hit_rate_pct": len(hits) / n * 100.0,
        "incorrect_hits": incorrect,
        "incorrect_rate_pct": (incorrect / len(hits) * 100.0) if hits else 0.0,
        "incorrect_upper95_pct": clopper_pearson_upper(incorrect, len(hits)) * 100.0 if hits else float("nan"),
        "base_mean_ms": mean_llm_ms,
        "base_p50_ms": _pct(base_lat, 50),
        "base_p95_ms": _pct(base_lat, 95),
        "prop_mean_ms": _mean(prop_lat),
        "prop_p50_ms": _pct(prop_lat, 50),
        "prop_p95_ms": _pct(prop_lat, 95),
        "hit_mean_ms": mean_hit_ms,
        "hit_p50_ms": _pct([total_ms(p) for p in hits], 50),
        "hit_embedding_ms": _mean([float(resp(p)["latency_ms"].get("embedding_ms") or 0) for p in hits]),
        "hit_lookup_ms": _mean([float(resp(p)["latency_ms"].get("cache_lookup_ms") or 0) for p in hits]),
        "miss_mean_ms": _mean([total_ms(p) for p in misses]),
        "miss_overhead_ms": miss_overhead_ms,
        "bypass_mean_ms": _mean([total_ms(p) for p in bypass]),
        "latency_reduction_pct": lat_red,
        "cost_reduction_pct": cost_red,
        "base_cost_usd": sum(base_cost),
        "prop_cost_usd": sum(prop_cost),
        "savings_per_1k_usd": savings_per_req * 1000.0,
        "embedding_cost_per_req_usd": emb_cost_per_req,
        "breakeven_hit_rate_latency_pct": be_latency * 100.0,
        "breakeven_hit_rate_cost_pct": be_cost * 100.0,
        "infra_usd_per_hour": infra_usd_per_hour,
        "infra_breakeven_requests_per_hour": infra_be_rph,
        "categories": categories,
        "hard_negatives": hard_negs,
        "paraphrase_hit_similarities": paraphrase_hits,
        "demo": demo,
    }


# ----------------------------------------------------------------------------- calibration chart
def plot_calibration_sweep(calibration_path: Path, out_png: Path) -> Path | None:
    """Hit rate and incorrect-hit rate vs. threshold, with tau* and the error limit marked (static PNG)."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("[chart] matplotlib not installed - skipping calibration sweep chart")
        return None

    report = json.loads(calibration_path.read_text(encoding="utf-8"))
    sweep = sorted(report["sweep"], key=lambda r: r["threshold"])
    taus = [r["threshold"] for r in sweep]
    hit = [r["hit_rate"] * 100 for r in sweep]
    wrong = [r["incorrect_cache_hit_rate"] * 100 for r in sweep]
    tau_star = float(report["selected_threshold"])
    limit = float(report.get("max_incorrect_hit_rate_target", 0.05)) * 100

    blue, orange = "#257de0", "#f47230"          # validated categorical slots 1-2 (light surface)
    ink, ink2, grid = "#191919", "#666666", "#e6e6e6"
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    fig.patch.set_facecolor("white")
    ax.plot(taus, hit, color=blue, linewidth=2, solid_capstyle="round", label="Cache hit rate")
    ax.plot(taus, wrong, color=orange, linewidth=2, solid_capstyle="round", label="Incorrect hits (% of hits)")
    ax.axhline(limit, color=ink2, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(taus[-1], limit + 1.2, f"{limit:.0f}% error limit", color=ink2, fontsize=9, ha="right", va="bottom")
    ax.axvline(tau_star, color=ink2, linewidth=1)
    sel = next(r for r in sweep if abs(r["threshold"] - tau_star) < 1e-9)
    ax.plot([tau_star], [sel["hit_rate"] * 100], marker="o", markersize=8, color=blue,
            markeredgecolor="white", markeredgewidth=2, zorder=5)
    ax.annotate(f"tau* = {tau_star:.2f}\nhit rate {sel['hit_rate'] * 100:.1f}%, 0 incorrect" if sel["incorrect_cache_hit_rate"] == 0
                else f"tau* = {tau_star:.2f}", xy=(tau_star, sel["hit_rate"] * 100), xytext=(10, 12),
                textcoords="offset points", color=ink, fontsize=9)
    # direct labels at the line ends
    ax.text(taus[-1] + 0.005, hit[-1], "Hit rate", color=ink, fontsize=9, va="center")
    ax.text(taus[-1] + 0.005, wrong[-1], "Incorrect", color=ink, fontsize=9, va="center")
    ax.set_xlim(taus[0], taus[-1] + 0.07)
    ax.set_ylim(0, max(max(hit), max(wrong)) * 1.15)
    ax.set_xlabel("Similarity threshold (tau)", color=ink2, fontsize=10)
    ax.set_ylabel("Percent of validation queries / hits", color=ink2, fontsize=10)
    ax.set_title(f"Threshold calibration on the validation split (n={report.get('validation_query_count', len(sweep))})",
                 color=ink, fontsize=11, loc="left")
    ax.grid(axis="y", color=grid, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(grid)
    ax.tick_params(colors=ink2, labelsize=9)
    ax.legend(loc="upper right", bbox_to_anchor=(0.97, 0.88), frameon=False, fontsize=9, labelcolor=ink)
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, facecolor="white")
    plt.close(fig)
    return out_png


# ----------------------------------------------------------------------------- break-even chart
def plot_breakeven(run: dict[str, Any], out_png: Path) -> Path | None:
    """Expected mean latency and token cost vs. hit rate, from this run's measured averages (static PNG).

    latency(h) = h * H + (1 - h) * (L + O)     cost(h) = (1 - h) * C + e
    H = mean hit latency, L = mean baseline latency, O = mean added overhead per miss,
    C = mean LLM cost per baseline request, e = mean embedding cost per request.
    """
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    big_l, big_h, over = run["base_mean_ms"], run["hit_mean_ms"], run["miss_overhead_ms"]
    if any(math.isnan(x) for x in (big_l, big_h, over)):
        return None
    c_llm = run["base_cost_usd"] / run["n"] * 1000.0          # $ per 1,000 requests without cache
    e_emb = run["embedding_cost_per_req_usd"] * 1000.0
    hs = [i / 100 for i in range(61)]
    lat = [h * big_h + (1 - h) * (big_l + over) for h in hs]
    cost = [(1 - h) * c_llm + e_emb for h in hs]
    h_obs = run["hit_rate_pct"] / 100
    h_be = run["breakeven_hit_rate_latency_pct"] / 100

    blue, ink, ink2, grid = "#257de0", "#191919", "#666666", "#e6e6e6"
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2), dpi=150)
    fig.patch.set_facecolor("white")
    panels = [
        (axes[0], lat, big_l, "Mean latency per request (ms)", "No cache", f"{big_l:,.0f} ms"),
        (axes[1], cost, c_llm, "Token cost per 1,000 requests (USD)", "No cache", f"${c_llm:.3f}"),
    ]
    for ax, ys, base, title, base_label, base_txt in panels:
        ax.plot([h * 100 for h in hs], ys, color=blue, linewidth=2, solid_capstyle="round")
        ax.axhline(base, color=ink2, linewidth=1, linestyle=(0, (4, 3)))
        ax.text(60, base, f"  {base_label} ({base_txt})", color=ink2, fontsize=8.5, va="bottom", ha="right")
        y_obs = ys[min(range(len(hs)), key=lambda i: abs(hs[i] - h_obs))]
        ax.plot([h_obs * 100], [y_obs], marker="o", markersize=8, color=blue, markeredgecolor="white",
                markeredgewidth=2, zorder=5)
        ax.annotate(f"measured: {h_obs * 100:.1f}% hits", xy=(h_obs * 100, y_obs), xytext=(6, -16),
                    textcoords="offset points", color=ink, fontsize=8.5)
        ax.set_title(title, color=ink, fontsize=10, loc="left")
        ax.set_xlabel("Cache hit rate (%)", color=ink2, fontsize=9)
        ax.set_xlim(0, 60)
        ax.grid(axis="y", color=grid, linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(grid)
        ax.tick_params(colors=ink2, labelsize=8.5)
    if 0 < h_be < 0.6:
        axes[0].axvline(h_be * 100, color=ink2, linewidth=1)
        axes[0].text(h_be * 100, axes[0].get_ylim()[0], f" break-even {h_be * 100:.1f}% hits", color=ink2,
                     fontsize=8.5, va="bottom")
    fig.suptitle(f"When the semantic cache pays off - modelled from measured averages ({run['name']}, tau={run['threshold']})",
                 color=ink, fontsize=10.5, x=0.01, ha="left")
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, facecolor="white")
    plt.close(fig)
    return out_png


# ----------------------------------------------------------------------------- report
def render_markdown(runs: list[dict[str, Any]]) -> str:
    out: list[str] = ["# Semantic Cache - Extended Results Analysis", ""]
    out.append("Generated by `experiments/analyze_results.py` from the raw benchmark JSONL records. "
               "Latency reductions and cost savings are paired by query and bootstrapped (5,000 resamples, seed 489).")
    out.append("")

    # Side-by-side comparison
    out.append("## Approach comparison")
    out.append("")
    header = "| Metric | No cache (baseline) | " + " | ".join(f"{r['name']} (tau={r['threshold']})" for r in runs) + " |"
    out.append(header)
    out.append("|" + "---|" * (2 + len(runs)))
    b0 = runs[0]

    def row(label: str, base_val: str, key_fn) -> None:
        out.append(f"| {label} | {base_val} | " + " | ".join(key_fn(r) for r in runs) + " |")

    row("Queries", str(b0["n"]), lambda r: str(r["n"]))
    row("Cache hit rate", "0.0%", lambda r: _fmt(r["hit_rate_pct"], 1, "%") + f" ({r['hits']}/{r['n']})")
    row("Incorrect hits (95% upper bound)", "n/a",
        lambda r: f"{r['incorrect_hits']} of {r['hits']} ({_fmt(r['incorrect_rate_pct'], 1, '%')}, <= {_fmt(r['incorrect_upper95_pct'], 1, '%')})")
    row("Mean latency", _fmt(b0["base_mean_ms"], 0, " ms"), lambda r: _fmt(r["prop_mean_ms"], 0, " ms"))
    row("p50 latency", _fmt(b0["base_p50_ms"], 0, " ms"), lambda r: _fmt(r["prop_p50_ms"], 0, " ms"))
    row("p95 latency", _fmt(b0["base_p95_ms"], 0, " ms"), lambda r: _fmt(r["prop_p95_ms"], 0, " ms"))
    row("Latency reduction [95% CI]", "-",
        lambda r: f"{_fmt(r['latency_reduction_pct'][0])}% [{_fmt(r['latency_reduction_pct'][1])}, {_fmt(r['latency_reduction_pct'][2])}]")
    row("Total token cost", f"${b0['base_cost_usd']:.6f}", lambda r: f"${r['prop_cost_usd']:.6f}")
    row("Cost reduction [95% CI]", "-",
        lambda r: f"{_fmt(r['cost_reduction_pct'][0])}% [{_fmt(r['cost_reduction_pct'][1])}, {_fmt(r['cost_reduction_pct'][2])}]")
    row("Savings per 1,000 requests", "-", lambda r: f"${r['savings_per_1k_usd']:.4f}")
    out.append("")
    out.append("Each run has its own baseline pass over the same queries; the baseline column shows the first run's. "
               "The 95% upper bound on incorrect hits is the exact one-sided Clopper-Pearson bound.")
    out.append("")

    # Where the latency goes
    out.append("## Where the latency goes")
    out.append("")
    out.append("| Run | Hit mean (p50) | of which embedding / vector lookup | Miss mean | Added overhead per miss | Bypass mean |")
    out.append("|---|---|---|---|---|---|")
    for r in runs:
        out.append(f"| {r['name']} | {_fmt(r['hit_mean_ms'], 0)} ms ({_fmt(r['hit_p50_ms'], 0)} ms) | "
                   f"{_fmt(r['hit_embedding_ms'], 0)} ms / {_fmt(r['hit_lookup_ms'], 1)} ms | {_fmt(r['miss_mean_ms'], 0)} ms | "
                   f"{_fmt(r['miss_overhead_ms'], 0)} ms | {_fmt(r['bypass_mean_ms'], 0) + ' ms' if r['bypassed'] else 'none'} |")
    out.append("")

    # Break-even
    out.append("## Break-even points")
    out.append("")
    out.append("| Run | Hit rate needed to cut mean latency | Hit rate needed to cut token cost | Observed hit rate |"
               + (" Requests/hour to pay for cache infra |" if any(r["infra_usd_per_hour"] for r in runs) else ""))
    out.append("|---|---|---|---|" + ("---|" if any(r["infra_usd_per_hour"] for r in runs) else ""))
    for r in runs:
        line = (f"| {r['name']} | {_fmt(r['breakeven_hit_rate_latency_pct'], 1, '%')} | "
                f"{_fmt(r['breakeven_hit_rate_cost_pct'], 2, '%')} | {_fmt(r['hit_rate_pct'], 1, '%')} |")
        if any(x["infra_usd_per_hour"] for x in runs):
            rph = r["infra_breakeven_requests_per_hour"]
            line += f" {_fmt(rph, 0) if rph else 'n/a'} (at ${r['infra_usd_per_hour']}/h) |"
        out.append(line)
    out.append("")
    out.append("Latency break-even: h* = O / (L - H + O), with O = mean added overhead per miss, L = mean baseline "
               "latency, H = mean hit latency. Cost break-even: embedding cost per request / mean LLM cost per request.")
    out.append("")

    # Per-category
    for r in runs:
        out.append(f"## Per-category breakdown - {r['name']}")
        out.append("")
        out.append("| Category | Queries | Hits | Incorrect hits | Bypassed | Mean latency baseline -> cache |")
        out.append("|---|---|---|---|---|---|")
        cats = sorted(r["categories"], key=lambda c: CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 99)
        for cat in cats:
            c = r["categories"][cat]
            out.append(f"| {cat} | {c['n']} | {c['hits']} | {c['incorrect']} | {c['bypassed']} | "
                       f"{_fmt(_mean(c['base_ms']), 0)} -> {_fmt(_mean(c['prop_ms']), 0)} ms |")
        out.append("")

    # Separation margin
    for r in runs:
        tau = r["threshold"] if isinstance(r["threshold"], (int, float)) else None
        if not r["hard_negatives"]:
            continue
        out.append(f"## Closest hard negatives - {r['name']}")
        out.append("")
        if r["paraphrase_hit_similarities"]:
            ph = r["paraphrase_hit_similarities"]
            out.append(f"Paraphrase hits scored {ph[0]:.3f}-{ph[-1]:.3f} (lowest accepted paraphrase: {ph[0]:.3f}).")
            out.append("")
        out.append("| Query | Best similarity to a cached entry | Margin below tau | Outcome |")
        out.append("|---|---|---|---|")
        for h in r["hard_negatives"][:5]:
            margin = f"{tau - h['similarity']:+.3f}" if tau is not None else "n/a"
            outcome = "WRONG HIT" if h["hit"] else "miss (correct)"
            q = h["query"] if len(h["query"]) <= 90 else h["query"][:87] + "..."
            out.append(f"| {h['query_id']}: {q} | {h['similarity']:.3f} | {margin} | {outcome} |")
        out.append("")

    # Live-demo candidates (first run only = the calibrated one)
    d = runs[0].get("demo") or {}
    if d.get("paraphrase") and d.get("paraphrase_seed"):
        out.append(f"## Live-demo candidates - {runs[0]['name']} (tau={runs[0]['threshold']})")
        out.append("")
        out.append("Taken from measured results, so the demo matches the reported numbers. Send each seed first, "
                   "then the follow-up, in a fresh `tenant_id`.")
        out.append("")
        out.append(f"1. **Paraphrase hit** (similarity {d['paraphrase_similarity']:.3f}, "
                   f"the least-similar correct hit that still cleared tau by at least {DEMO_MARGIN:.2f}):")
        out.append(f"   - seed: `{d['paraphrase_seed']}`")
        out.append(f"   - paraphrase: `{d['paraphrase']}`")
        if d.get("hard_negative") and d.get("hard_negative_seed"):
            out.append(f"2. **Hard negative correctly missed** (best similarity {d['hard_negative_similarity']:.3f}, "
                       f"the closest labelled near-miss that still stayed at least {DEMO_MARGIN:.2f} below tau):")
            out.append(f"   - seed: `{d['hard_negative_seed']}`")
            out.append(f"   - near-miss: `{d['hard_negative']}`")
        out.append("")

    # Repeated runs
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        groups.setdefault(str(r["threshold"]), []).append(r)
    repeated = {k: v for k, v in groups.items() if len(v) > 1}
    if repeated:
        out.append("## Repeated runs (mean +/- std)")
        out.append("")
        out.append("| tau | Runs | Hit rate | Latency reduction | Cost reduction | Incorrect hits |")
        out.append("|---|---|---|---|---|---|")
        for tau, rs in repeated.items():
            def ms(vals: list[float]) -> str:
                return f"{statistics.mean(vals):.1f} +/- {statistics.stdev(vals):.1f}"
            out.append(f"| {tau} | {len(rs)} | {ms([x['hit_rate_pct'] for x in rs])}% | "
                       f"{ms([x['latency_reduction_pct'][0] for x in rs])}% | {ms([x['cost_reduction_pct'][0] for x in rs])}% | "
                       f"{sum(x['incorrect_hits'] for x in rs)} of {sum(x['hits'] for x in rs)} |")
        out.append("")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description="Extended statistical analysis of semantic-cache benchmark runs.")
    parser.add_argument("--run", action="append", required=True, metavar="NAME=DIR",
                        help="Benchmark output directory to analyse (repeatable), e.g. calibrated=experiments/results")
    parser.add_argument("--cache-infra-usd-per-hour", type=float, default=None,
                        help="Hourly cost of the cache-only infrastructure (e.g. Managed Redis) for the break-even volume")
    parser.add_argument("--out", default="experiments/results/analysis.md")
    parser.add_argument("--json-out", default=None, help="Optional path for the raw numbers as JSON")
    parser.add_argument("--demo-margin", type=float, default=0.02,
                        help="Minimum distance from tau for the live-demo examples (default 0.02)")
    parser.add_argument("--calibration", default="experiments/results/calibration_report.json",
                        help="Calibration report to chart (skipped if the file does not exist)")
    args = parser.parse_args()

    global DEMO_MARGIN
    DEMO_MARGIN = args.demo_margin
    runs = []
    for spec in args.run:
        name, _, path = spec.partition("=")
        if not path:
            name, path = Path(spec).name, spec
        runs.append(analyze_run(name, Path(path), args.cache_infra_usd_per_hour))

    md = render_markdown(runs)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n-> {out_path}")
    if runs[0].get("demo", {}).get("paraphrase"):
        demo_path = out_path.parent / "demo_candidates.json"
        demo_path.write_text(json.dumps({"run": runs[0]["name"], "threshold": runs[0]["threshold"], **runs[0]["demo"]},
                                        indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"-> {demo_path}")
    be_png = plot_breakeven(runs[0], out_path.parent / "breakeven_hit_rate.png")
    if be_png:
        print(f"-> {be_png}")
    cal_path = Path(args.calibration)
    if cal_path.is_file():
        png = plot_calibration_sweep(cal_path, out_path.parent / "calibration_sweep.png")
        if png:
            print(f"-> {png}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(runs, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
