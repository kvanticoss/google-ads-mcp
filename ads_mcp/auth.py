"""Domain allowlist authorization for the MCP server.

Restricts which authenticated Google accounts may use the server, based on the
domain portion of their verified email address. The allowlist is read from the
``GOOGLE_ADS_MCP_ALLOWED_DOMAINS`` environment variable as a JSON array of
domain strings, e.g. ``["example.com", "foo.org"]``.

This only governs OAuth (HTTP transport) access. In stdio mode there is no
OAuth token to inspect, so the check is a no-op there.

Note on the matched claim: ``GoogleProvider`` does not expose Google's
``hd`` (Workspace hosted-domain) claim, so the domain is parsed from the
``email`` claim. We therefore require ``email_verified`` to be true before
trusting it; an unverified email address is attacker-controllable.
"""

import json
import logging
import os

from fastmcp.exceptions import AuthorizationError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext

logger = logging.getLogger(__name__)

ALLOWED_DOMAINS_ENV = "GOOGLE_ADS_MCP_ALLOWED_DOMAINS"


def load_allowed_domains(raw: str | None) -> frozenset[str]:
    """Parses the allowed-domains value into a normalized set of domains.

    Args:
        raw: The raw environment-variable value, or None.

    Returns:
        A frozenset of lower-cased domains. An empty set means "no restriction"
        (the variable was unset or empty).

    Raises:
        ValueError: If the value is set but is not a JSON array of strings.
    """
    if raw is None or not raw.strip():
        return frozenset()

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{ALLOWED_DOMAINS_ENV} must be a JSON array of domain strings; "
            f"failed to parse JSON: {exc}"
        ) from exc

    if not isinstance(parsed, list) or not all(
        isinstance(domain, str) for domain in parsed
    ):
        raise ValueError(
            f"{ALLOWED_DOMAINS_ENV} must be a JSON array of domain strings, "
            f"got: {parsed!r}"
        )

    # Normalize: strip whitespace, lower-case, drop a leading '@', drop blanks.
    domains = {domain.strip().lstrip("@").lower() for domain in parsed}
    domains.discard("")
    return frozenset(domains)


def _email_is_verified(claims: dict) -> bool:
    """Returns whether the email claim is verified.

    Google surfaces this either as a bool (from the userinfo endpoint) or as the
    string "true" (from the tokeninfo endpoint), so both are accepted.
    """
    verified = claims.get("email_verified")
    if verified is True:
        return True
    return isinstance(verified, str) and verified.lower() == "true"


class DomainAllowlistMiddleware(Middleware):
    """Rejects authenticated requests whose email domain is not allowlisted.

    The domain portion of the verified email claim is matched exactly against
    the configured allowlist (so ``mail.example.com`` does not match
    ``example.com``). Requests without an OAuth token (stdio transport) are
    allowed, because the allowlist only governs remote OAuth access.
    """

    def __init__(self, allowed_domains: frozenset[str]):
        if not allowed_domains:
            raise ValueError(
                "DomainAllowlistMiddleware requires a non-empty allowlist"
            )
        self._allowed_domains = allowed_domains

    async def on_request(
        self,
        context: MiddlewareContext,
        call_next: CallNext,
    ):
        # on_request fires for every client request (initialize, tools/call,
        # resources/read, prompts/get, and all list operations), so enforcing
        # here covers the whole surface in one place.
        self._enforce()
        return await call_next(context)

    def _enforce(self) -> None:
        token = get_access_token()
        if token is None:
            # No OAuth token => stdio transport; the allowlist does not apply.
            return

        claims = token.claims or {}
        email = (claims.get("email") or "").strip().lower()

        if not _email_is_verified(claims) or "@" not in email:
            logger.warning(
                "Rejecting request: missing or unverified email claim"
            )
            raise AuthorizationError(
                "Access denied: a verified email address is required."
            )

        domain = email.rsplit("@", 1)[1]
        if domain not in self._allowed_domains:
            logger.warning(
                "Rejecting request from disallowed email domain: %s", domain
            )
            raise AuthorizationError(
                "Access denied: your account's email domain is not permitted."
            )


def get_allowlist_middleware() -> DomainAllowlistMiddleware | None:
    """Builds the allowlist middleware from the environment, if configured.

    Returns:
        A configured middleware instance, or None if no allowlist is set.

    Raises:
        ValueError: If the allowlist env var is set but malformed.
    """
    allowed_domains = load_allowed_domains(os.environ.get(ALLOWED_DOMAINS_ENV))
    if not allowed_domains:
        return None
    return DomainAllowlistMiddleware(allowed_domains)
