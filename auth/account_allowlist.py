"""
Allowlist of Google accounts that may use this server.

Configured with ``WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS``: a comma-separated
list of email addresses, matched case-insensitively. When the variable is set,
only those accounts get through; everyone else is rejected with a clear
message.

The check runs in three places so that no single code path can bypass it:

1. OAuth callback: right after Google returns the authorization code and
   before the server issues its own token, the signed-in account is checked.
   A rejected account sees an error page in the browser and no token is
   issued.
2. Token verification: every request that carries a bearer token is
   re-checked against the allowlist, so a token issued before the allowlist
   was tightened stops working immediately.
3. Tool calls: the auth middleware checks the resolved user before any tool
   runs, which also covers the non-OAuth (stdio / session) code paths.

When OAuth 2.1 runs over HTTP the variable is required (see
``require_allowlist_for_http``), so the server cannot be exposed to the
internet with an open door by accident.
"""

from __future__ import annotations

import contextvars
import logging
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

ALLOWLIST_ENV = "WORKSPACE_MCP_ALLOWED_GOOGLE_ACCOUNTS"


class AccountNotAllowedError(PermissionError):
    """Raised when a Google account is not on the allowlist."""

    def __init__(self, email: Optional[str]):
        self.email = email
        super().__init__(rejection_message(email))


def get_allowed_accounts() -> frozenset[str]:
    """Return the configured allowlist (lower-cased), or an empty set."""
    raw = os.getenv(ALLOWLIST_ENV, "")
    return frozenset(
        entry.strip().lower() for entry in raw.split(",") if entry.strip()
    )


def is_allowlist_enabled() -> bool:
    return bool(get_allowed_accounts())


def is_account_allowed(email: Optional[str]) -> bool:
    """True if the account may use the server.

    With no allowlist configured every account is allowed (local/stdio use).
    With an allowlist, a missing email is always rejected.
    """
    allowed = get_allowed_accounts()
    if not allowed:
        return True
    if not email:
        return False
    return email.strip().lower() in allowed


def rejection_message(email: Optional[str]) -> str:
    who = f"Das Google-Konto '{email}'" if email else "Ein Google-Konto ohne E-Mail-Adresse"
    who_en = f"The Google account '{email}'" if email else "A Google account without an email address"
    return (
        f"{who} ist für diesen Drive-Connector nicht freigegeben. "
        "Bitte mit einem freigegebenen Konto anmelden. / "
        f"{who_en} is not allowed to use this Drive connector. "
        "Sign in with an allowed account."
    )


def check_account(email: Optional[str]) -> None:
    """Raise AccountNotAllowedError if the account is not allowed."""
    if not is_account_allowed(email):
        logger.warning("Rejected Google account not on allowlist: %r", email)
        raise AccountNotAllowedError(email)


def _email_from_access_token(access_token: Any) -> Optional[str]:
    email = getattr(access_token, "email", None)
    if not email:
        claims = getattr(access_token, "claims", None) or {}
        email = claims.get("email")
    return email


def _email_verified(access_token: Any) -> bool:
    claims = getattr(access_token, "claims", None) or {}
    value = claims.get("email_verified")
    if value is None:
        # Not reported (e.g. ExternalOAuthProvider, which reads the email from
        # Google's userinfo API). Only an explicit "false" rejects.
        return True
    if isinstance(value, str):
        return value.lower() == "true"
    return bool(value)


def require_allowlist_for_http() -> None:
    """Fail closed: OAuth 2.1 over HTTP must have an allowlist.

    Set ``WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT=true`` to deliberately run
    without one.
    """
    if is_allowlist_enabled():
        logger.info(
            "Google account allowlist active (%d account(s)).",
            len(get_allowed_accounts()),
        )
        return
    if os.getenv("WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT", "").lower() == "true":
        logger.warning(
            "No Google account allowlist: ANY Google account can use this server "
            "(WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT=true)."
        )
        return
    raise RuntimeError(
        f"{ALLOWLIST_ENV} must be set when OAuth 2.1 runs over HTTP, e.g. "
        f"{ALLOWLIST_ENV}=you@example.com. Set "
        "WORKSPACE_MCP_ALLOW_ANY_GOOGLE_ACCOUNT=true to run without one."
    )


# --------------------------------------------------------------------------
# Token verification wrapper (layer 2)
# --------------------------------------------------------------------------


class AllowlistTokenVerifier:
    """Wraps a FastMCP TokenVerifier and drops tokens of non-allowed accounts."""

    def __init__(self, inner: Any):
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def verify_token(self, token: str):
        result = await self._inner.verify_token(token)
        if result is None:
            return None
        email = _email_from_access_token(result)
        if not is_account_allowed(email) or (
            is_allowlist_enabled() and not _email_verified(result)
        ):
            logger.warning(
                "Bearer token rejected: Google account %r is not on the allowlist "
                "or its email is not verified.",
                email,
            )
            return None
        return result


# --------------------------------------------------------------------------
# GoogleProvider subclass (layers 1 and 2)
# --------------------------------------------------------------------------

# Set while the OAuth callback runs; the wrapped token exchange writes the
# rejected email into it so the callback can render a clear error page.
_callback_rejection: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "_callback_rejection", default=None
)


def build_allowlist_google_provider_class():
    """Return a GoogleProvider subclass that enforces the allowlist.

    Built lazily so this module can be imported without FastMCP's auth stack.
    """
    from fastmcp.server.auth.providers.google import GoogleProvider
    from fastmcp.server.auth.oauth_proxy.ui import create_error_html
    from starlette.responses import HTMLResponse

    class AllowlistGoogleProvider(GoogleProvider):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            # Keep the unfiltered verifier to read the email of a rejected
            # account during the callback.
            self._unfiltered_token_validator = self._token_validator
            self._token_validator = AllowlistTokenVerifier(self._token_validator)

        def _create_upstream_oauth_client(self):
            client = super()._create_upstream_oauth_client()
            original_fetch_token = client.fetch_token
            provider = self

            async def fetch_token_checked(*args, **kwargs):
                tokens = await original_fetch_token(*args, **kwargs)
                holder = _callback_rejection.get()
                if holder is not None and is_allowlist_enabled():
                    email = None
                    verified = False
                    access = (tokens or {}).get("access_token")
                    if access:
                        info = await provider._unfiltered_token_validator.verify_token(
                            access
                        )
                        if info is not None:
                            email = _email_from_access_token(info)
                            verified = _email_verified(info)
                    if not is_account_allowed(email) or not verified:
                        holder["email"] = email
                        logger.warning(
                            "OAuth sign-in rejected: Google account %r is not on "
                            "the allowlist.",
                            email,
                        )
                        raise AccountNotAllowedError(email)
                return tokens

            client.fetch_token = fetch_token_checked
            return client

        async def register_client(self, client_info):
            # FastMCP only checks redirect URIs at /authorize; reject clients
            # with foreign redirect URIs already at registration.
            patterns = self._allowed_client_redirect_uris
            if patterns is not None:
                from fastmcp.server.auth.redirect_validation import (
                    validate_redirect_uri,
                )
                from mcp.server.auth.provider import RegistrationError

                for uri in client_info.redirect_uris or []:
                    if not validate_redirect_uri(str(uri), patterns):
                        logger.warning(
                            "Client registration rejected: redirect URI %s not allowed",
                            uri,
                        )
                        raise RegistrationError(
                            error="invalid_redirect_uri",
                            error_description=(
                                f"Redirect URI {uri} is not allowed on this server."
                            ),
                        )
            await super().register_client(client_info)

        async def _handle_idp_callback(self, request):
            holder: dict = {}
            reset = _callback_rejection.set(holder)
            try:
                response = await super()._handle_idp_callback(request)
            finally:
                _callback_rejection.reset(reset)
            if "email" in holder:
                html = create_error_html(
                    error_title="Konto nicht freigegeben / Account not allowed",
                    error_message=rejection_message(holder["email"]),
                )
                return HTMLResponse(content=html, status_code=403)
            return response

    return AllowlistGoogleProvider


def wrap_provider_verify_token(provider: Any) -> None:
    """Apply the allowlist to a provider's public ``verify_token``.

    Used for ExternalOAuthProvider, which validates raw Google access tokens
    itself instead of going through the OAuth proxy.
    """
    original = provider.verify_token

    class _Inner:
        verify_token = staticmethod(original)

    provider.verify_token = AllowlistTokenVerifier(_Inner()).verify_token  # type: ignore[method-assign]
