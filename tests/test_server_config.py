"""configure_server_for_http fails closed and wires the GCS backend."""

import pytest

import core.server as cs
from auth.account_allowlist import ALLOWLIST_ENV


@pytest.fixture
def http_oauth(monkeypatch):
    monkeypatch.setenv("MCP_ENABLE_OAUTH21", "true")
    monkeypatch.setenv("WORKSPACE_MCP_STATELESS_MODE", "true")
    monkeypatch.setenv("WORKSPACE_EXTERNAL_URL", "https://mcp.example.test")
    monkeypatch.setenv("FASTMCP_SERVER_AUTH_GOOGLE_JWT_SIGNING_KEY", "k" * 40)
    monkeypatch.delenv("WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT", raising=False)
    from auth.oauth_config import reload_oauth_config

    reload_oauth_config()
    cs.set_transport_mode("streamable-http")
    saved_auth = cs.server.auth
    yield monkeypatch
    cs.server.auth = saved_auth
    cs._auth_provider = None
    reload_oauth_config()


def test_refuses_to_start_without_allowlist(http_oauth):
    http_oauth.delenv(ALLOWLIST_ENV, raising=False)
    with pytest.raises(RuntimeError, match=ALLOWLIST_ENV):
        cs.configure_server_for_http()


def test_gcs_backend_requires_bucket(http_oauth):
    http_oauth.setenv(ALLOWLIST_ENV, "you@gmail.com")
    http_oauth.setenv("WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND", "gcs")
    http_oauth.delenv("WORKSPACE_MCP_OAUTH_PROXY_GCS_BUCKET", raising=False)
    with pytest.raises(RuntimeError, match="GCS_BUCKET"):
        cs.configure_server_for_http()


def test_gcs_backend_and_allowlist_provider_wired(http_oauth):
    from auth.account_allowlist import AllowlistTokenVerifier
    from core.gcs_store import GCSStore

    http_oauth.setenv(ALLOWLIST_ENV, "you@gmail.com")
    http_oauth.setenv("WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND", "gcs")
    http_oauth.setenv("WORKSPACE_MCP_OAUTH_PROXY_GCS_BUCKET", "my-bucket")
    http_oauth.setenv(
        "WORKSPACE_MCP_ALLOWED_CLIENT_REDIRECT_URIS",
        "https://claude.ai/api/mcp/auth_callback",
    )
    cs.configure_server_for_http()
    provider = cs.get_auth_provider()
    assert type(provider).__name__ == "AllowlistGoogleProvider"
    assert isinstance(provider._token_validator, AllowlistTokenVerifier)
    assert provider._allowed_client_redirect_uris == [
        "https://claude.ai/api/mcp/auth_callback"
    ]
    # FernetEncryptionWrapper around GCSStore
    inner = getattr(provider._client_storage, "key_value", None) or getattr(
        provider._client_storage, "_key_value", None
    )
    assert isinstance(inner, GCSStore)


def test_claude_redirect_uri_accepted_and_others_rejected():
    from fastmcp.server.auth.redirect_validation import validate_redirect_uri

    allowed = ["https://claude.ai/api/mcp/auth_callback"]
    assert validate_redirect_uri("https://claude.ai/api/mcp/auth_callback", allowed)
    assert not validate_redirect_uri("https://evil.example/cb", allowed)
