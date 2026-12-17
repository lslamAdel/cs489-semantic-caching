"""Direct Azure Blob Storage integration (Rubric B3: raw / processed / results).

Reads datasets directly from `raw/` and `processed/` containers and writes experiment
logs, tables, and charts directly to `results/` using Azure Managed Identity
(`DefaultAzureCredential` with `Storage Blob Data Contributor` RBAC role).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from backend.app.config import Settings

logger = logging.getLogger(__name__)


class BlobStorageService:
    """Async Azure Blob Storage client using passwordless Managed Identity."""

    def __init__(self, settings: Settings, blob_service_client: Any | None = None) -> None:
        self._settings = settings
        self._client = blob_service_client
        self._credential: Any | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self._settings.azure_storage_account_url) or self._client is not None

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._settings.azure_storage_account_url:
            raise RuntimeError("AZURE_STORAGE_ACCOUNT_URL is not configured.")

        from azure.identity.aio import DefaultAzureCredential
        from azure.storage.blob.aio import BlobServiceClient

        cred_kwargs: dict[str, Any] = {}
        if self._settings.azure_client_id:
            cred_kwargs["managed_identity_client_id"] = self._settings.azure_client_id
        self._credential = DefaultAzureCredential(**cred_kwargs)
        self._client = BlobServiceClient(
            account_url=self._settings.azure_storage_account_url,
            credential=self._credential,
        )
        return self._client

    async def upload_bytes(
        self,
        *,
        container_name: str,
        blob_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Upload raw bytes directly to Azure Blob Storage and return the blob URI."""
        from azure.storage.blob import ContentSettings

        client = await self._get_client()
        blob_client = client.get_blob_client(container=container_name, blob=blob_name)
        await blob_client.upload_blob(
            data,
            overwrite=True,
            content_settings=ContentSettings(content_type=content_type),
        )
        return str(blob_client.url)

    async def upload_json(self, *, container_name: str, blob_name: str, payload: Any) -> str:
        """Serialize Python object as UTF-8 JSON and write directly to Blob Storage."""
        encoded = json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode("utf-8")
        return await self.upload_bytes(
            container_name=container_name,
            blob_name=blob_name,
            data=encoded,
            content_type="application/json; charset=utf-8",
        )

    async def download_json(self, *, container_name: str, blob_name: str) -> Any:
        """Read and deserialize a JSON dataset or artifact directly from Blob Storage."""
        client = await self._get_client()
        blob_client = client.get_blob_client(container=container_name, blob=blob_name)
        stream = await blob_client.download_blob()
        raw_bytes = await stream.readall()
        return json.loads(raw_bytes.decode("utf-8"))

    async def list_blobs(self, *, container_name: str, prefix: str = "") -> list[str]:
        """List blob names inside a container under optional prefix."""
        client = await self._get_client()
        container_client = client.get_container_client(container_name)
        names: list[str] = []
        async for blob in container_client.list_blobs(name_starts_with=prefix or None):
            names.append(str(blob.name))
        return names

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        if self._credential is not None:
            await self._credential.close()
            self._credential = None
