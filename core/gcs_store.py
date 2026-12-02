"""Google Cloud Storage backend for FastMCP's OAuth proxy storage.

Holds what the OAuth proxy must remember between requests: the client
registration claude.ai made, the Google access and refresh tokens, and the
mapping from issued tokens to them. With this store a Cloud Run service can
scale to zero and still accept the tokens it issued before.

Each entry is one object ``<prefix><collection>/<key>.json`` in the bucket.
The values written here are already Fernet-encrypted by the wrapper in
``core/server.py``; the bucket adds Google's encryption at rest on top.

Authentication uses Application Default Credentials, i.e. the Cloud Run
service account. It needs ``roles/storage.objectUser`` on the bucket, and
nothing else.
"""

from __future__ import annotations

import asyncio
import string
from typing import Any, Optional

from key_value.aio._utils.managed_entry import ManagedEntry
from key_value.aio._utils.sanitization import HybridSanitizationStrategy
from key_value.aio.stores.base import BaseStore

_SAFE_CHARS = string.ascii_letters + string.digits + "-_."


class GCSStore(BaseStore):
    def __init__(
        self,
        *,
        bucket_name: str,
        prefix: str = "oauth-proxy/",
        client: Optional[Any] = None,
    ) -> None:
        if not bucket_name:
            raise ValueError("GCSStore requires a bucket name")
        sanitizer = HybridSanitizationStrategy(allowed_characters=_SAFE_CHARS)
        super().__init__(
            key_sanitization_strategy=sanitizer,
            collection_sanitization_strategy=sanitizer,
            stable_api=True,
        )
        self._bucket_name = bucket_name
        self._prefix = prefix if not prefix or prefix.endswith("/") else prefix + "/"
        self._client = client
        self._bucket = None

    async def _setup(self) -> None:
        if self._client is None:
            from google.cloud import storage

            self._client = await asyncio.to_thread(storage.Client)
        # bucket() makes no API call; permissions are checked on first use.
        self._bucket = self._client.bucket(self._bucket_name)

    def _object_name(self, *, collection: str, key: str) -> str:
        collection, key = self._sanitize_collection_and_key(
            collection=collection, key=key
        )
        return f"{self._prefix}{collection}/{key}.json"

    async def _get_managed_entry(
        self, *, key: str, collection: str
    ) -> ManagedEntry | None:
        from google.api_core.exceptions import NotFound

        blob = self._bucket.blob(self._object_name(collection=collection, key=key))
        try:
            data = await asyncio.to_thread(blob.download_as_bytes)
        except NotFound:
            return None
        entry = self._serialization_adapter.load_json(json_str=data.decode("utf-8"))
        if entry.is_expired:
            await self._delete_blob(blob)
            return None
        return entry

    async def _put_managed_entry(
        self, *, key: str, collection: str, managed_entry: ManagedEntry
    ) -> None:
        blob = self._bucket.blob(self._object_name(collection=collection, key=key))
        payload = self._serialization_adapter.dump_json(entry=managed_entry)
        await asyncio.to_thread(
            blob.upload_from_string, payload, content_type="application/json"
        )

    async def _delete_managed_entry(self, *, key: str, collection: str) -> bool:
        blob = self._bucket.blob(self._object_name(collection=collection, key=key))
        return await self._delete_blob(blob)

    @staticmethod
    async def _delete_blob(blob: Any) -> bool:
        from google.api_core.exceptions import NotFound

        try:
            await asyncio.to_thread(blob.delete)
            return True
        except NotFound:
            return False
