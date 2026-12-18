"""End-to-end benchmark orchestrator running Baseline vs. Proposed Semantic Cache."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from experiments.baseline import run_baseline_experiment
from experiments.evaluation import (
    evaluate_runs,
    generate_charts,
    upload_results_to_blob,
    write_comparison_artifacts,
)
from experiments.http_client import get_json, load_query_dataset, post_json, write_jsonl
from experiments.semantic_cache import run_semantic_cache_experiment


def _change(reduction_pct: float, better: str, worse: str) -> str:
    """Readable direction for a reduction percentage (positive = improvement)."""
    return f"{abs(reduction_pct):.1f}% {better if reduction_pct >= 0 else worse}"


def _pair_key(rec: dict) -> str:
    """QQP queries from the same pair share `source` idx; other datasets fall back to query_id."""
    src = str(rec.get("source") or "")
    return src.split("idx=")[1].split()[0] if "idx=" in src else str(rec["query_id"])


def exclude_failed_pairs(
    base_records: list[dict], prop_records: list[dict], skipped: list[dict]
) -> tuple[list[dict], list[dict], dict]:
    """Drop every query whose pair had a refused/failed request in either approach, from BOTH approaches."""
    bad_keys = {_pair_key(s) for s in skipped}
    keep = lambda r: _pair_key(r) not in bad_keys
    base_kept = [r for r in base_records if keep(r)]
    prop_kept = [r for r in prop_records if keep(r)]
    common = {str(r["query_id"]) for r in base_kept} & {str(r["query_id"]) for r in prop_kept}
    base_kept = [r for r in base_kept if str(r["query_id"]) in common]
    prop_kept = [r for r in prop_kept if str(r["query_id"]) in common]
    all_ids = {str(r["query_id"]) for r in base_records} | {str(r["query_id"]) for r in prop_records} | {
        str(s["query_id"]) for s in skipped
    }
    return base_kept, prop_kept, {
        "reason": "Requests refused by Azure OpenAI (content filter) or failing after retries; their whole "
                  "QQP pair is removed from both approaches so the comparison stays matched.",
        "skipped": skipped,
        "excluded_pair_keys": sorted(bad_keys),
        "excluded_query_ids": sorted(all_ids - common),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Execute controlled head-to-head Baseline vs. Semantic Cache benchmark."
    )
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="Target FastAPI base URL (e.g., Azure Load Balancer IP)")
    parser.add_argument("--dataset", default="data/processed/test_queries.json")
    parser.add_argument("--threshold", type=float, default=None, help="Similarity threshold tau* (loads calibration_report.json if omitted)")
    parser.add_argument("--calibration-file", default="experiments/results/calibration_report.json")
    parser.add_argument("--output-dir", default="experiments/results")
    parser.add_argument("--from-blob", action="store_true", help="Read test_queries.json directly from Azure Blob Storage `processed/`")
    parser.add_argument("--upload-to-blob", action="store_true", help="Upload all raw logs, tables, and charts directly to Azure Blob Storage `results/`")
    args = parser.parse_args()

    health = get_json(args.api_url, "/health")
    print(
        f"[Target Health] status={health.get('status')} instance={health.get('instance_name')} "
        f"zone={health.get('availability_zone')} cache_backend={health.get('cache_backend')} auth={health.get('auth_mode')}"
    )

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cal_path = Path(args.calibration_file)
    cal_report = json.loads(cal_path.read_text(encoding="utf-8")) if cal_path.is_file() else None

    if args.threshold is not None:
        tau = args.threshold
    elif cal_report and "selected_threshold" in cal_report:
        tau = float(cal_report["selected_threshold"])
        print(f"Using calibrated validation threshold tau* = {tau:.2f} from {cal_path}")
    else:
        tau = 0.86
        print(f"No calibration file found; defaulting to tau = {tau:.2f}")

    queries = load_query_dataset(args.dataset, from_blob=args.from_blob)
    post_json(args.api_url, "/api/v1/metrics/reset", {})

    base_path = out_dir / "baseline_results.jsonl"
    prop_path = out_dir / "semantic_cache_results.jsonl"

    skipped: list[dict] = []
    print(f"\n=== Phase 1/3: Running Approach A (Baseline, N={len(queries)}) ===")
    base_records = run_baseline_experiment(
        api_url=args.api_url, queries=queries, output_path=base_path, skipped=skipped
    )

    print(f"\n=== Phase 2/3: Running Approach B (Proposed Semantic Cache, tau*={tau:.2f}, N={len(queries)}) ===")
    prop_records = run_semantic_cache_experiment(
        api_url=args.api_url,
        queries=queries,
        threshold=tau,
        output_path=prop_path,
        flush_before_run=True,
        skipped=skipped,
    )

    excluded_path = out_dir / "excluded_queries.json"
    base_records, prop_records, excluded = exclude_failed_pairs(base_records, prop_records, skipped)
    write_jsonl(base_path, base_records)
    write_jsonl(prop_path, prop_records)
    excluded_path.write_text(json.dumps(excluded, indent=2, ensure_ascii=False), encoding="utf-8")
    if excluded["excluded_query_ids"]:
        print(
            f"\n[Excluded] {len(excluded['skipped'])} request(s) were refused or failed; removed their "
            f"{len(excluded['excluded_pair_keys'])} QQP pair(s) = {len(excluded['excluded_query_ids'])} queries "
            f"from BOTH approaches (kept {len(base_records)}). Details -> {excluded_path}"
        )

    print("\n=== Phase 3/3: Computing 10 Evaluation Metrics & Generating Charts ===")
    summary = evaluate_runs(base_records, prop_records)
    json_p, csv_p, md_p = write_comparison_artifacts(summary, out_dir)
    chart_paths = generate_charts(summary, out_dir, cal_report)

    p = summary["proposed"]
    print(
        f"\n[Benchmark Complete]\n"
        f"  Mean Latency : {summary['baseline']['mean_latency_ms']:.1f} ms -> {p['mean_latency_ms']:.1f} ms "
        f"({_change(p['mean_latency_reduction_pct'], 'faster', 'slower')})\n"
        f"  Cache Hits   : {p['cache_hits']}/{summary['query_count']} ({p['cache_hit_rate_pct']:.1f}%)\n"
        f"  Avoided Calls: {p['avoided_llm_requests']} ({p['avoided_llm_requests_pct']:.1f}%)\n"
        f"  Net Savings  : ${p['estimated_cost_savings_usd']:.6f} ({_change(p['estimated_cost_savings_pct'], 'cheaper', 'more expensive')})\n"
        f"  Incorrect Hit: {p['incorrect_cache_hit_rate_pct']:.2f}% ({p['incorrect_cache_hits']} false positives)\n"
        f"  Report       : {md_p}"
    )

    if args.upload_to_blob:
        run_tag = datetime.now(UTC).strftime("run_%Y%m%dT%H%M%SZ")
        files = [base_path, prop_path, json_p, csv_p, md_p, excluded_path, *chart_paths]
        if cal_path.is_file():
            files.append(cal_path)
        urls = asyncio.run(upload_results_to_blob(files, run_prefix=run_tag))
        # Also update `latest/` prefix in Blob Storage
        asyncio.run(upload_results_to_blob(files, run_prefix="latest"))
        print(f"Synced {len(urls)} experiment artifacts to Azure Blob Storage `results/{run_tag}/` and `results/latest/`.")


if __name__ == "__main__":
    main()
