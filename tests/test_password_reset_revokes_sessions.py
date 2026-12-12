# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes
"""A recovery reset invalidates every browser session and API token."""

from __future__ import annotations

from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.auth.device_verification import generar_token_recuperacion
from cacao_accounting.cache import cache
from cacao_accounting.config import configuracion
from cacao_accounting.database import User, database

PASSWORD = "Current-Password-2026!"
NEW_PASSWORD = "Recovered-Password-2026!"


def _crear_app():
    """Create an isolated Cloud app for browser, API, and reset requests."""
    application = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SECRET_KEY": "password-reset-revocation-test-key",
        }
    )
    with application.app_context():
        database.create_all()
        database.session.add(
            User(
                id="reset-user",
                user="reset-user",
                name="Reset User",
                password=proteger_passwd(PASSWORD),
                active=True,
                classification="system",
                e_mail="reset@example.com",
            )
        )
        database.session.commit()
    return application


def _login_actual_and_token(application, tokens_emitidos):
    """Authenticate a browser and capture its valid API token."""
    browser_client = application.test_client()
    login_response = browser_client.post("/login", data={"usuario": "reset-user", "acceso": PASSWORD})
    assert login_response.status_code == 302
    assert browser_client.get("/auth/profile").status_code == 200

    with application.app_context():
        user = database.session.get(User, "reset-user")
        assert user is not None
        old_token = tokens_emitidos[-1]
        assert user.token_matches(old_token) is True
        reset_token = generar_token_recuperacion(user.id)
        database.session.commit()
        assert user.auth_version == 0
    return browser_client, old_token, reset_token


def _complete_password_reset(application, reset_token: str) -> None:
    """Complete the public reset flow and confirm the password change committed."""
    reset_client = application.test_client()
    reset_url = f"/auth/reset-password/{reset_token}"
    assert reset_client.get(reset_url).status_code == 200
    with application.app_context():
        user = database.session.get(User, "reset-user")
        assert user is not None and user.auth_version == 0

    response = reset_client.post(
        reset_url,
        data={"new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
    )
    assert response.status_code == 302


def _assert_old_credentials_rejected(browser_client, api_client, old_token: str) -> None:
    """Confirm committed recovery revokes old browser and API credentials."""
    assert browser_client.get("/auth/profile").status_code == 302
    assert api_client.get("/api/test", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401


def _assert_new_password_and_token_work(application, old_token: str, tokens_emitidos) -> None:
    """A new login uses the new auth version and produces a valid new API token."""
    client = application.test_client()
    response = client.post("/login", data={"usuario": "reset-user", "acceso": NEW_PASSWORD})
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert session.get("_user_id") == "reset-user"
        assert session.get("_auth_version") == 1

    new_token = tokens_emitidos[-1]
    assert new_token != old_token
    with application.app_context():
        user = database.session.get(User, "reset-user")
        assert user is not None and user.auth_version == 1
        assert user.token_matches(new_token) is True

    new_api_client = application.test_client()
    response = new_api_client.get("/api/test", headers={"Authorization": f"Bearer {new_token}"})
    assert response.status_code == 200


def test_password_reset_revoca_sesiones_y_jwt_sin_afectar_nuevo_login(monkeypatch, tokens_emitidos):
    """Only a fresh password login works after the recovery transaction commits."""

    def fail_cache_delete(_key: str) -> None:
        raise RuntimeError("cache unavailable")

    monkeypatch.setattr(cache, "delete", fail_cache_delete)
    application = _crear_app()
    try:
        browser_client, old_token, reset_token = _login_actual_and_token(application, tokens_emitidos)
        api_client = application.test_client()
        assert api_client.get("/api/test", headers={"Authorization": f"Bearer {old_token}"}).status_code == 200
        _complete_password_reset(application, reset_token)
        _assert_old_credentials_rejected(browser_client, api_client, old_token)
        _assert_new_password_and_token_work(application, old_token, tokens_emitidos)
    finally:
        with application.app_context():
            database.session.remove()
            database.engine.dispose()
