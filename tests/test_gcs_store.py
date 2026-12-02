"""GCSStore against an in-memory fake of the google-cloud-storage client."""

import asyncio

import pytest
from google.api_core.exceptions import NotFound

from core.gcs_store import GCSStore


class _FakeBlob:
    def __init__(self, objects, name):
        self._objects = objects
        self.name = name

    def download_as_bytes(self):
        if self.name not in self._objects:
            raise NotFound("missing")
        return self._objects[self.name]

    def upload_from_string(self, data, content_type=None):
        if isinstance(data, str):
            data = data.encode()
        self._objects[self.name] = data

    def delete(self):
        if self.name not in self._objects:
            raise NotFound("missing")
        del self._objects[self.name]


class _FakeBucket:
    def __init__(self, objects):
        self._objects = objects

    def blob(self, name):
        return _FakeBlob(self._objects, name)


class _FakeClient:
    def __init__(self):
        self.objects = {}
        self.bucket_names = []

    def bucket(self, name):
        self.bucket_names.append(name)
        return _FakeBucket(self.objects)


def _store(client):
    return GCSStore(bucket_name="my-bucket", prefix="oauth-proxy", client=client)


def test_put_get_delete_roundtrip():
    client = _FakeClient()
    store = _store(client)

    async def run():
        await store.put(key="k1", value={"a": 1}, collection="clients")
        assert await store.get(key="k1", collection="clients") == {"a": 1}
        assert await store.delete(key="k1", collection="clients") is True
        assert await store.get(key="k1", collection="clients") is None
        assert await store.delete(key="k1", collection="clients") is False

    asyncio.run(run())
    assert client.bucket_names == ["my-bucket"]


def test_objects_live_under_prefix_with_safe_names():
    client = _FakeClient()
    store = _store(client)
    asyncio.run(store.put(key="user:x/../y", value={"v": 1}, collection="tokens"))
    (name,) = client.objects
    assert name.startswith("oauth-proxy/tokens/")
    assert name.endswith(".json")
    # the key cannot add path segments of its own
    assert name.count("/") == 2


def test_expired_entries_are_dropped():
    client = _FakeClient()
    store = _store(client)

    async def run():
        await store.put(key="k", value={"a": 1}, collection="c", ttl=0.01)
        await asyncio.sleep(0.05)
        assert await store.get(key="k", collection="c") is None

    asyncio.run(run())
    assert client.objects == {}


def test_values_are_encrypted_at_rest_with_fernet_wrapper():
    from cryptography.fernet import Fernet
    from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

    client = _FakeClient()
    store = FernetEncryptionWrapper(
        key_value=_store(client), fernet=Fernet(Fernet.generate_key())
    )

    async def run():
        await store.put(key="t", value={"refresh_token": "1//secret-refresh"}, collection="c")
        assert (await store.get(key="t", collection="c"))["refresh_token"] == "1//secret-refresh"

    asyncio.run(run())
    raw = b"".join(client.objects.values())
    assert b"secret-refresh" not in raw


def test_bucket_required():
    with pytest.raises(ValueError):
        GCSStore(bucket_name="")
