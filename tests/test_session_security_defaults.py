# SPDX-License-Identifier: Apache-2.0
"""Check that incomplete configuration preserves browser protections."""

import pytest

from cacao_accounting import _csrf_ssl_strict_default, _session_cookie_secure_default


@pytest.mark.parametrize("raw", [None, "", "  ", "invalid", "true", "1"])
def test_browser_protections_default_on(monkeypatch, raw):
    """Missing or unrecognized values must keep both protections enabled."""
    for name in ("CACAO_SESSION_COOKIE_SECURE", "CACAO_CSRF_SSL_STRICT"):
        if raw is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, raw)
    assert _session_cookie_secure_default()
    assert _csrf_ssl_strict_default()


@pytest.mark.parametrize("raw", ["0", " False ", "NO", "n", "off"])
def test_browser_protections_independent_opt_out(monkeypatch, raw):
    """An explicit override must affect only the chosen setting."""
    monkeypatch.setenv("CACAO_SESSION_COOKIE_SECURE", raw)
    monkeypatch.delenv("CACAO_CSRF_SSL_STRICT", raising=False)
    assert not _session_cookie_secure_default()
    assert _csrf_ssl_strict_default()
    monkeypatch.delenv("CACAO_SESSION_COOKIE_SECURE")
    monkeypatch.setenv("CACAO_CSRF_SSL_STRICT", raw)
    assert _session_cookie_secure_default()
    assert not _csrf_ssl_strict_default()
