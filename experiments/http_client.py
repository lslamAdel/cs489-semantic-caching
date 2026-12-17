"""Shared HTTP helper and dataset loader for reproducible experiment scripts."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def post_json(base_url: str, path: str, payload: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    """Send HTTP POST JSON request to the deployed FastAPI service and return decoded JSON."""
    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} calling {url}: {err_body}") from exc


def get_json(base_url: str, path: str, timeout: float = 15.0) -> dict[str, Any]:
    """Send HTTP GET request to the deployed FastAPI service and return decoded JSON."""
    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_query_dataset(dataset_path: str, *, from_blob: bool = False) -> list[dict[str, Any]]:
    """Load query list either directly from Azure Blob Storage `processed/` or local JSON."""
    if from_blob:
        from backend.app.config import get_settings
        from backend.app.services.storage_service import BlobStorageService

        async def _fetch() -> list[dict[str, Any]]:
            settings = get_settings()
            storage = BlobStorageService(settings)
            try:
                blob_name = Path(dataset_path).name
                data = await storage.download_json(
                    container_name=settings.azure_storage_container_processed,
                    blob_name=blob_name,
                )
                return list(data)
            finally:
                await storage.close()

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_fetch())
        # Called from inside a running event loop (e.g. calibrate_threshold): run in a worker thread
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, _fetch()).result()

    path = Path(dataset_path)
    if not path.is_file():
        raise FileNotFoundError(
            f"Dataset '{dataset_path}' not found. Run `python -m experiments.build_datasets` first."
        )
    return list(json.loads(path.read_text(encoding="utf-8")))


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    """Write list of dicts to newline-delimited JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read newline-delimited JSON records."""
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if stripped:
                records.append(json.loads(stripped))
    return records
