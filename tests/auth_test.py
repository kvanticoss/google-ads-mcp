"""Test cases for the domain allowlist auth module."""

import asyncio
import unittest
from unittest import mock

from fastmcp.exceptions import AuthorizationError

from ads_mcp import auth


class _FakeToken:
    """Minimal stand-in for fastmcp's AccessToken."""

    def __init__(self, claims):
        self.claims = claims


class LoadAllowedDomainsTest(unittest.TestCase):
    """Tests for parsing the allowlist environment value."""

    def test_unset_returns_empty(self):
        self.assertEqual(auth.load_allowed_domains(None), frozenset())

    def test_blank_returns_empty(self):
        self.assertEqual(auth.load_allowed_domains("   "), frozenset())

    def test_parses_array(self):
        self.assertEqual(
            auth.load_allowed_domains('["example.com", "foo.org"]'),
            frozenset({"example.com", "foo.org"}),
        )

    def test_normalizes_case_whitespace_and_at(self):
        self.assertEqual(
            auth.load_allowed_domains('[" Example.COM ", "@Foo.Org"]'),
            frozenset({"example.com", "foo.org"}),
        )

    def test_drops_blank_entries(self):
        self.assertEqual(
            auth.load_allowed_domains('["example.com", "", "  "]'),
            frozenset({"example.com"}),
        )

    def test_invalid_json_raises(self):
        with self.assertRaises(ValueError):
            auth.load_allowed_domains("not-json")

    def test_non_array_raises(self):
        with self.assertRaises(ValueError):
            auth.load_allowed_domains('{"allowed": ["example.com"]}')

    def test_non_string_entries_raise(self):
        with self.assertRaises(ValueError):
            auth.load_allowed_domains('["example.com", 5]')


class DomainAllowlistMiddlewareTest(unittest.TestCase):
    """Tests for the request-level domain enforcement."""

    def setUp(self):
        self.middleware = auth.DomainAllowlistMiddleware(
            frozenset({"example.com"})
        )

    def _run(self, token):
        """Runs on_request with get_access_token patched to return token."""
        called = {"next": False}

        async def call_next(_context):
            called["next"] = True
            return "ok"

        async def invoke():
            with mock.patch.object(
                auth, "get_access_token", return_value=token
            ):
                return await self.middleware.on_request(mock.Mock(), call_next)

        result = asyncio.run(invoke())
        return result, called["next"]

    def test_requires_non_empty_allowlist(self):
        with self.assertRaises(ValueError):
            auth.DomainAllowlistMiddleware(frozenset())

    def test_no_token_is_allowed(self):
        # stdio transport: no OAuth token, allowlist does not apply.
        result, proceeded = self._run(None)
        self.assertEqual(result, "ok")
        self.assertTrue(proceeded)

    def test_allowed_domain_proceeds(self):
        token = _FakeToken(
            {"email": "user@example.com", "email_verified": True}
        )
        result, proceeded = self._run(token)
        self.assertEqual(result, "ok")
        self.assertTrue(proceeded)

    def test_allowed_domain_string_verified_proceeds(self):
        # tokeninfo can surface email_verified as the string "true".
        token = _FakeToken(
            {"email": "User@Example.com", "email_verified": "true"}
        )
        result, proceeded = self._run(token)
        self.assertEqual(result, "ok")
        self.assertTrue(proceeded)

    def test_disallowed_domain_rejected(self):
        token = _FakeToken({"email": "user@evil.com", "email_verified": True})
        with self.assertRaises(AuthorizationError):
            self._run(token)

    def test_subdomain_does_not_match(self):
        token = _FakeToken(
            {"email": "user@mail.example.com", "email_verified": True}
        )
        with self.assertRaises(AuthorizationError):
            self._run(token)

    def test_unverified_email_rejected(self):
        token = _FakeToken(
            {"email": "user@example.com", "email_verified": False}
        )
        with self.assertRaises(AuthorizationError):
            self._run(token)

    def test_missing_email_rejected(self):
        token = _FakeToken({"email_verified": True})
        with self.assertRaises(AuthorizationError):
            self._run(token)


class GetAllowlistMiddlewareTest(unittest.TestCase):
    """Tests for the environment-driven factory."""

    def test_unset_returns_none(self):
        with mock.patch.dict("os.environ", {}, clear=False) as _:
            import os

            os.environ.pop(auth.ALLOWED_DOMAINS_ENV, None)
            self.assertIsNone(auth.get_allowlist_middleware())

    def test_set_returns_middleware(self):
        with mock.patch.dict(
            "os.environ",
            {auth.ALLOWED_DOMAINS_ENV: '["example.com"]'},
        ):
            middleware = auth.get_allowlist_middleware()
            self.assertIsInstance(middleware, auth.DomainAllowlistMiddleware)


if __name__ == "__main__":
    unittest.main()
