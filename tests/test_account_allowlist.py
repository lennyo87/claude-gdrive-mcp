"""Google account allowlist: parsing, token check, OAuth callback, tool calls."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from auth import account_allowlist as al

ALLOWED = "you@gmail.com"


@pytest.fixture
def allowlist(monkeypatch):
    monkeypatch.setenv(al.ALLOWLIST_ENV, f" {ALLOWED.upper()} , ")
    monkeypatch.delenv("WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT", raising=False)


def test_parsing_is_case_insensitive_and_trims(allowlist):
    assert al.get_allowed_accounts() == frozenset({ALLOWED})
    assert al.is_account_allowed("You@GMail.com")
    assert not al.is_account_allowed("someone@gmail.com")
    assert not al.is_account_allowed(None)
    assert not al.is_account_allowed("")


def test_no_allowlist_allows_everyone(monkeypatch):
    monkeypatch.delenv(al.ALLOWLIST_ENV, raising=False)
    assert al.is_account_allowed("anyone@example.com")


def test_rejection_message_is_clear(allowlist):
    with pytest.raises(al.AccountNotAllowedError) as exc:
        al.check_account("intruder@example.com")
    msg = str(exc.value)
    assert "intruder@example.com" in msg
    assert "nicht freigegeben" in msg
    assert "not allowed" in msg


def test_http_requires_allowlist(monkeypatch):
    monkeypatch.delenv(al.ALLOWLIST_ENV, raising=False)
    monkeypatch.delenv("WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT", raising=False)
    with pytest.raises(RuntimeError, match=al.ALLOWLIST_ENV):
        al.require_allowlist_for_http()
    monkeypatch.setenv("WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT", "true")
    al.require_allowlist_for_http()  # explicit opt-out


def test_http_with_allowlist_ok(allowlist):
    al.require_allowlist_for_http()


# ---------------------------------------------------------------- verifier


class _FakeVerifier:
    def __init__(self, email, verified=True):
        self.email = email
        self.verified = verified
        self.required_scopes = ["openid"]

    async def verify_token(self, token):
        if token == "bad":
            return None
        return SimpleNamespace(
            token=token,
            claims={"email": self.email, "email_verified": self.verified},
        )


def test_token_verifier_allows_listed_account(allowlist):
    v = al.AllowlistTokenVerifier(_FakeVerifier(ALLOWED))
    assert asyncio.run(v.verify_token("tok")) is not None
    assert v.required_scopes == ["openid"]  # attribute passthrough


def test_token_verifier_rejects_other_account(allowlist):
    v = al.AllowlistTokenVerifier(_FakeVerifier("other@gmail.com"))
    assert asyncio.run(v.verify_token("tok")) is None


def test_token_verifier_rejects_unverified_email(allowlist):
    v = al.AllowlistTokenVerifier(_FakeVerifier(ALLOWED, verified="false"))
    assert asyncio.run(v.verify_token("tok")) is None


def test_token_verifier_passes_through_invalid(allowlist):
    v = al.AllowlistTokenVerifier(_FakeVerifier(ALLOWED))
    assert asyncio.run(v.verify_token("bad")) is None


def test_wrap_provider_verify_token(allowlist):
    provider = _FakeVerifier("other@gmail.com")
    al.wrap_provider_verify_token(provider)
    assert asyncio.run(provider.verify_token("tok")) is None


# ---------------------------------------------------------- OAuth callback


def _make_provider():
    cls = al.build_allowlist_google_provider_class()
    from key_value.aio.stores.memory import MemoryStore

    return cls(
        client_id="test-client.apps.googleusercontent.com",
        client_secret="test-client-secret-value",
        base_url="https://mcp.example.test",
        client_storage=MemoryStore(),
        jwt_signing_key="x" * 32,
        require_authorization_consent=False,
    )


async def _run_callback(provider, monkeypatch, email):
    from authlib.integrations.httpx_client import AsyncOAuth2Client
    from fastmcp.server.auth.oauth_proxy.models import OAuthTransaction
    from starlette.requests import Request

    async def fake_fetch_token(self, *args, **kwargs):
        return {"access_token": "ya29.fake", "expires_in": 3600, "token_type": "Bearer"}

    monkeypatch.setattr(AsyncOAuth2Client, "fetch_token", fake_fetch_token)
    provider._unfiltered_token_validator = _FakeVerifier(email)

    txn = OAuthTransaction(
        txn_id="txn123",
        client_id="client-abc",
        client_redirect_uri="https://claude.ai/api/mcp/auth_callback",
        client_state="state-xyz",
        code_challenge="c" * 43,
        code_challenge_method="S256",
        scopes=["openid"],
        created_at=time.time(),
    )
    await provider._transaction_store.put(key="txn123", value=txn, ttl=600)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/oauth2callback",
        "query_string": b"code=idp-code&state=txn123",
        "headers": [],
    }
    return await provider._handle_idp_callback(Request(scope))


def test_callback_rejects_other_account_with_clear_page(allowlist, monkeypatch):
    provider = _make_provider()
    resp = asyncio.run(_run_callback(provider, monkeypatch, "intruder@gmail.com"))
    assert resp.status_code == 403
    body = resp.body.decode()
    assert "intruder@gmail.com" in body
    assert "nicht freigegeben" in body


def test_callback_allows_listed_account(allowlist, monkeypatch):
    provider = _make_provider()
    resp = asyncio.run(_run_callback(provider, monkeypatch, ALLOWED))
    assert resp.status_code == 302
    assert resp.headers["location"].startswith(
        "https://claude.ai/api/mcp/auth_callback?code="
    )


def test_provider_token_validator_is_wrapped(allowlist):
    provider = _make_provider()
    assert isinstance(provider._token_validator, al.AllowlistTokenVerifier)


# ------------------------------------------------------- tool-call layers


class _FakeFastMCPContext:
    def __init__(self, email):
        self._state = {"authenticated_user_email": email}

    async def get_state(self, key):
        return self._state.get(key)


def test_middleware_rejects_other_account(allowlist):
    from fastmcp.exceptions import ToolError
    from auth.auth_info_middleware import AuthInfoMiddleware

    ctx = SimpleNamespace(fastmcp_context=_FakeFastMCPContext("x@gmail.com"))
    with pytest.raises(ToolError, match="nicht freigegeben"):
        asyncio.run(AuthInfoMiddleware()._enforce_account_allowlist(ctx))


def test_middleware_allows_listed_account(allowlist):
    from auth.auth_info_middleware import AuthInfoMiddleware

    ctx = SimpleNamespace(fastmcp_context=_FakeFastMCPContext(ALLOWED))
    asyncio.run(AuthInfoMiddleware()._enforce_account_allowlist(ctx))


def test_service_decorator_rejects_other_account(allowlist, monkeypatch):
    """Even if a request got past the auth layers, no Google service is built."""
    from auth import service_decorator as sd

    async def fake_ctx(name):
        return "x@gmail.com", "oauth21", None

    monkeypatch.setattr(sd, "_get_auth_context", fake_ctx)
    monkeypatch.setattr(sd, "is_oauth21_enabled", lambda: True)
    built = []

    async def fake_get_service(*a, **k):
        built.append(1)
        raise AssertionError("must not be reached")

    monkeypatch.setattr(sd, "get_authenticated_google_service_oauth21", fake_get_service)

    @sd.require_google_service("drive", "drive_read")
    async def tool(service, user_google_email: str):
        return "ran"

    with pytest.raises(al.AccountNotAllowedError):
        asyncio.run(tool())
    assert not built


def _make_provider_with_redirects(patterns):
    cls = al.build_allowlist_google_provider_class()
    from key_value.aio.stores.memory import MemoryStore

    return cls(
        client_id="test-client.apps.googleusercontent.com",
        client_secret="test-client-secret-value",
        base_url="https://mcp.example.test",
        client_storage=MemoryStore(),
        jwt_signing_key="x" * 32,
        allowed_client_redirect_uris=patterns,
    )


def _client_info(uri):
    from mcp.shared.auth import OAuthClientInformationFull

    return OAuthClientInformationFull(
        client_id="cid",
        redirect_uris=[uri],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
    )


def test_registration_rejects_foreign_redirect_uri():
    from mcp.server.auth.provider import RegistrationError

    provider = _make_provider_with_redirects(
        ["https://claude.ai/api/mcp/auth_callback"]
    )
    with pytest.raises(RegistrationError):
        asyncio.run(provider.register_client(_client_info("https://evil.example/cb")))


def test_registration_accepts_claude_redirect_uri():
    provider = _make_provider_with_redirects(
        ["https://claude.ai/api/mcp/auth_callback"]
    )
    asyncio.run(
        provider.register_client(
            _client_info("https://claude.ai/api/mcp/auth_callback")
        )
    )
    assert asyncio.run(provider.get_client("cid")) is not None
