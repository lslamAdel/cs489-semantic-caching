"""Quora Question Pairs (QQP) workloads for semantic-cache calibration and benchmarking.

Source: the QQP task of the GLUE benchmark (Wang et al., ICLR 2019), labelled validation split,
downloaded from the Hugging Face copy of GLUE (`nyu-mll/glue`, file
`qqp/validation-00000-of-00001.parquet`, columns `question1`, `question2`, `label`, `idx`).
The original Kaggle release (`question1`, `question2`, `is_duplicate`) is accepted too via --qqp-file.

How a pair becomes cache traffic
--------------------------------
Every sampled pair (q1, q2) contributes two queries to a single time-ordered stream:

* q1 -> ``canonical_seed``: first sighting of a question; the cache should miss and then store it.
* q2 -> later in the stream (random delay), after q1 has been cached:
    - label 1 (duplicate)      -> ``paraphrase``              (same ``intent_id`` as q1; a hit is CORRECT)
    - label 0 (not duplicate)  -> ``hard_negative_near_miss`` (own ``intent_id``;     a hit is INCORRECT)

QQP's non-duplicate pairs were selected by Quora to be topically related, so they are natural
"same topic, different question" hard negatives. A hit on *any* entry with a different intent counts as an
error, so the error rate is conservative (an unlabelled true duplicate elsewhere would be counted as wrong).

Determinism: the same file + seed + sizes always produce byte-identical outputs; the SHA-256 of the source
file is recorded so a re-run can prove it used the same data.
"""

from __future__ import annotations

import csv
import hashlib
import random
import re
import urllib.request
from pathlib import Path
from typing import Any

QQP_PARQUET_URL = (
    "https://huggingface.co/datasets/nyu-mll/glue/resolve/main/qqp/validation-00000-of-00001.parquet"
)
QQP_CITATION = (
    "Wang, A., Singh, A., Michael, J., Hill, F., Levy, O., & Bowman, S. R. (2019). GLUE: A Multi-Task "
    "Benchmark and Analysis Platform for Natural Language Understanding. ICLR 2019. "
    "QQP data: Iyer, S., Dandekar, N., & Csernai, K. (2017). First Quora Dataset Release: Question Pairs."
)

MIN_CHARS = 15
MAX_CHARS = 220
TENANT_ID = "cs489_eval"


# ----------------------------------------------------------------------------- loading
def download_qqp(dest: Path, url: str = QQP_PARQUET_URL, timeout: float = 120.0) -> Path:
    """Download the GLUE QQP validation parquet once (re-used if already present)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "cs489-semantic-caching/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as fh:
        while chunk := resp.read(1 << 20):
            fh.write(chunk)
    tmp.replace(dest)
    return dest


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_qqp_rows(path: Path) -> list[dict[str, Any]]:
    """Read QQP pairs from GLUE parquet, Kaggle CSV or GLUE TSV into {source_idx, question1, question2, label}."""
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise SystemExit("Reading parquet needs pyarrow:  pip install --user pyarrow") from exc
        raw = pq.read_table(path).to_pylist()
    elif suffix in (".csv", ".tsv"):
        with path.open(encoding="utf-8", newline="") as fh:
            raw = list(csv.DictReader(fh, delimiter="\t" if suffix == ".tsv" else ","))
    else:
        raise SystemExit(f"Unsupported QQP file type: {path} (use .parquet, .csv or .tsv)")

    rows: list[dict[str, Any]] = []
    for i, r in enumerate(raw):
        label = r.get("label", r.get("is_duplicate"))
        if label in (None, "", -1, "-1"):
            continue  # unlabelled (e.g. GLUE test split)
        rows.append(
            {
                "source_idx": int(r.get("idx", r.get("id", i)) or i),
                "question1": str(r.get("question1") or ""),
                "question2": str(r.get("question2") or ""),
                "label": int(label),
            }
        )
    return rows


# ----------------------------------------------------------------------------- sampling
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def eligible_pairs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep well-formed, distinct, reasonably short question pairs."""
    out = []
    for r in rows:
        q1, q2 = _clean(r["question1"]), _clean(r["question2"])
        if not (MIN_CHARS <= len(q1) <= MAX_CHARS and MIN_CHARS <= len(q2) <= MAX_CHARS):
            continue
        if _norm(q1) == _norm(q2):
            continue
        out.append({**r, "question1": q1, "question2": q2})
    return out


def sample_disjoint_splits(
    rows: list[dict[str, Any]], *, val_pairs: int, test_pairs: int, seed: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Balanced (50% duplicate / 50% not) samples; no question text appears twice across both splits."""
    rng = random.Random(seed)
    pool = eligible_pairs(rows)
    rng.shuffle(pool)
    used: set[str] = set()

    def take(n: int) -> list[dict[str, Any]]:
        want = {1: n // 2, 0: n - n // 2}
        picked: list[dict[str, Any]] = []
        for r in pool:
            if want[r["label"]] <= 0:
                continue
            k1, k2 = _norm(r["question1"]), _norm(r["question2"])
            if k1 in used or k2 in used:
                continue
            used.update((k1, k2))
            picked.append(r)
            want[r["label"]] -= 1
            if not any(want.values()):
                break
        if any(want.values()):
            raise SystemExit(f"Not enough eligible QQP pairs for the requested sizes (still missing {want}).")
        return picked

    test = take(test_pairs)   # take test first so its size is guaranteed
    val = take(val_pairs)
    return val, test


# ----------------------------------------------------------------------------- streams
def build_stream(pairs: list[dict[str, Any]], *, prefix: str, seed: int) -> list[dict[str, Any]]:
    """Interleave seeds and their later probes into one realistic arrival order."""
    rng = random.Random(seed)
    order = list(range(len(pairs)))
    rng.shuffle(order)
    n = len(pairs)
    events: list[tuple[float, int, str, dict[str, Any]]] = []
    for pos, pi in enumerate(order):
        pair = pairs[pi]
        seed_time = float(pos)
        probe_time = seed_time + 1 + rng.random() * n          # probe arrives after its seed
        events.append((seed_time, 0, "seed", pair))
        events.append((probe_time, 1, "probe", pair))
    events.sort(key=lambda e: (e[0], e[1]))

    queries: list[dict[str, Any]] = []
    for _t, _k, kind, pair in events:
        base = f"qqp_{pair['source_idx']}"
        is_dup = pair["label"] == 1
        if kind == "seed":
            text, intent, cat, expected = pair["question1"], base if is_dup else f"{base}_a", "canonical_seed", "miss_then_populate"
        elif is_dup:
            text, intent, cat, expected = pair["question2"], base, "paraphrase", "cache_hit"
        else:
            text, intent, cat, expected = pair["question2"], f"{base}_b", "hard_negative_near_miss", "cache_miss"
        queries.append(
            {
                "query_id": f"{prefix}_{len(queries) + 1:03d}",
                "query": text,
                "intent_id": intent,
                "category": cat,
                "expected_outcome": expected,
                "should_cache": True,
                "tenant_id": TENANT_ID,
                "source": f"glue/qqp validation idx={pair['source_idx']} label={pair['label']}",
            }
        )
    return queries


def build_qqp_datasets(
    source_file: Path, *, val_pairs: int, test_pairs: int, seed: int
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    rows = load_qqp_rows(source_file)
    val, test = sample_disjoint_splits(rows, val_pairs=val_pairs, test_pairs=test_pairs, seed=seed)
    raw_payload = {
        "dataset_version": "cs489-semcache-qqp-v1",
        "source": "GLUE QQP (Quora Question Pairs), labelled validation split",
        "source_url": QQP_PARQUET_URL,
        "source_file": source_file.name,
        "source_sha256": sha256_of(source_file),
        "source_labelled_pairs": len(rows),
        "citation": QQP_CITATION,
        "sampling": {
            "seed": seed,
            "validation_pairs": val_pairs,
            "test_pairs": test_pairs,
            "balance": "50% duplicate / 50% not duplicate per split",
            "filters": f"{MIN_CHARS}-{MAX_CHARS} characters per question, q1 != q2, no question reused across splits",
        },
        "validation_pairs": val,
        "test_pairs": test,
    }
    val_queries = build_stream(val, prefix="val", seed=seed + 1)
    test_queries = build_stream(test, prefix="test", seed=seed + 2)
    return raw_payload, val_queries, test_queries
