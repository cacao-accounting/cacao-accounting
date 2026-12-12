# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2285: emisión, uso, rotación y revocación de la credencial API.

El login del navegador emite un JWT y redirige sin exponerlo, por lo que un
integrador no tenía forma de obtener la credencial. Estas pruebas cubren la
acción explícita de Cloud: el secreto se muestra una sola vez, la huella
persistida sigue siendo la autoridad, la rotación invalida la credencial
anterior y la revocación no depende de la caché ni cierra la sesión web.
"""

from __future__ import annotations

from hashlib import sha256
import re

import pytest
from flask import Flask
from flask.testing import FlaskClient

from cacao_accounting import create_app
from cacao_accounting.auth import proteger_passwd
from cacao_accounting.config import configuracion
from cacao_accounting.database import Currency, Entity, Modules, User, UserCompanyAccess, database

PASSWORD = "api-credential-password"
CREDENTIAL_PATH = "/auth/api-credential"
PROFILE_PATH = "/auth/profile"
API_TEST_PATH = "/api/test"

LOCAL_COMPANY = "cacao"
FOREIGN_COMPANY = "otra"

CREDENTIAL_FIELD_PATTERN = re.compile(
    r"<textarea\b[^>]*>\s*(eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\s*</textarea>",
    re.DOTALL,
)


@pytest.fixture
def credential_app() -> Flask:
    """Crea una app Cloud aislada con usuarios de distinto alcance."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SECRET_KEY": "api-credential-test-secret-key-with-32-bytes",
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add_all(
            [
                Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
                Modules(module="accounting", default=True, enabled=True),
                Entity(
                    code=LOCAL_COMPANY,
                    name="Cacao",
                    company_name="Cacao Accounting SA",
                    tax_id="J-API-CACAO",
                    currency="NIO",
                    enabled=True,
                    status="default",
                ),
                Entity(
                    code=FOREIGN_COMPANY,
                    name="Otra",
                    company_name="Compañía Ajena SA",
                    tax_id="J-API-OTRA",
                    currency="NIO",
                    enabled=True,
                ),
            ]
        )
        database.session.commit()
        database.session.add_all(
            [
                User(
                    id="api_owner",
                    user="api_owner",
                    name="API Owner",
                    password=proteger_passwd(PASSWORD),
                    active=True,
                    company=LOCAL_COMPANY,
                ),
                User(
                    id="api_foreign",
                    user="api_foreign",
                    name="API Foreign",
                    password=proteger_passwd(PASSWORD),
                    active=True,
                    company=FOREIGN_COMPANY,
                ),
                User(
                    id="api_no_grants",
                    user="api_no_grants",
                    name="API Without Grants",
                    password=proteger_passwd(PASSWORD),
                    active=True,
                    company=LOCAL_COMPANY,
                ),
                User(
                    id="api_inactive",
                    user="api_inactive",
                    name="API Inactive",
                    password=proteger_passwd(PASSWORD),
                    active=False,
                    company=LOCAL_COMPANY,
                ),
                UserCompanyAccess(user_id="api_owner", company_code=LOCAL_COMPANY),
                UserCompanyAccess(user_id="api_foreign", company_code=FOREIGN_COMPANY),
                UserCompanyAccess(user_id="api_inactive", company_code=LOCAL_COMPANY),
            ]
        )
        database.session.commit()

    yield app

    with app.app_context():
        database.session.remove()


def _login(app: Flask, user_id: str) -> FlaskClient:
    """Authenticate through the browser login before testing credential actions."""
    client = app.test_client()
    with app.app_context():
        user = database.session.get(User, user_id)
        assert user is not None
        username = user.user
    response = client.post("/login", data={"usuario": username, "acceso": PASSWORD})
    assert response.status_code == 302
    return client


def _extract_credential(response) -> str:
    """Extract the credential delivered in the response's read-only field."""
    assert response.status_code == 200
    match = CREDENTIAL_FIELD_PATTERN.search(response.get_data(as_text=True))
    assert match is not None, "la respuesta no mostró la credencial en el campo de emisión"
    return match.group(1)


def _api_status(app: Flask, token: str) -> int:
    """Return the API response status for a credential using a fresh client."""
    with app.test_client() as api_client:
        response = api_client.get(API_TEST_PATH, headers={"Authorization": f"Bearer {token}"})
    return response.status_code


def _credential_hash(app: Flask, user_id: str) -> str | None:
    """Devuelve la huella persistida del usuario."""
    with app.app_context():
        user = database.session.get(User, user_id)
        assert user is not None
        return user.api_credential_hash


def test_emision_muestra_el_secreto_una_vez_y_permite_usarlo(credential_app):
    """La emisión entrega el JWT una sola vez y autentica la API sin Redis."""
    app = credential_app
    client = _login(app, "api_owner")

    initial_page = client.get(CREDENTIAL_PATH)
    assert initial_page.status_code == 200
    assert initial_page.headers["Cache-Control"] == "no-store, max-age=0"
    assert CREDENTIAL_FIELD_PATTERN.search(initial_page.get_data(as_text=True)) is None

    response = client.post(CREDENTIAL_PATH, data={"accion": "emitir"})
    assert response.status_code == 200
    token = _extract_credential(response)
    assert response.headers["Cache-Control"] == "no-store, max-age=0"
    assert "Location" not in response.headers
    assert token not in "".join(f"{key}:{value}" for key, value in response.headers.items())

    assert _api_status(app, token) == 200
    assert _credential_hash(app, "api_owner") == sha256(token.encode("utf-8")).hexdigest()

    # Un GET posterior no repite el secreto: solo la emisión lo muestra.
    follow_up = client.get(CREDENTIAL_PATH)
    assert follow_up.status_code == 200
    assert follow_up.headers["Cache-Control"] == "no-store, max-age=0"
    assert token not in follow_up.get_data(as_text=True)


def test_login_de_navegador_no_invalida_la_credencial(credential_app):
    """Un acceso nuevo del navegador conserva la credencial de integración."""
    app = credential_app
    client = _login(app, "api_owner")
    token = _extract_credential(client.post(CREDENTIAL_PATH, data={"accion": "emitir"}))

    browser = app.test_client()
    login = browser.post("/login", data={"usuario": "api_owner", "acceso": PASSWORD})
    assert login.status_code == 302

    with app.app_context():
        user = database.session.get(User, "api_owner")
        assert user is not None
        # El navegador persistió su propio JWT y la integración conservó su huella.
        assert user.api_token_hash is not None
        assert user.api_credential_hash == sha256(token.encode("utf-8")).hexdigest()

    assert _api_status(app, token) == 200

    # Rotar sigue invalidando únicamente la credencial de integración anterior.
    rotated = _extract_credential(browser.post(CREDENTIAL_PATH, data={"accion": "rotar"}))
    assert rotated != token
    assert _api_status(app, token) == 401
    assert _api_status(app, rotated) == 200


def test_rotacion_invalida_la_credencial_anterior(credential_app):
    """Rotar reemplaza la huella y deja de aceptar el JWT previo."""
    app = credential_app
    client = _login(app, "api_owner")

    first = _extract_credential(client.post(CREDENTIAL_PATH, data={"accion": "emitir"}))
    second = _extract_credential(client.post(CREDENTIAL_PATH, data={"accion": "rotar"}))

    assert first != second
    assert _api_status(app, first) == 401
    assert _api_status(app, second) == 200
    assert _credential_hash(app, "api_owner") == sha256(second.encode("utf-8")).hexdigest()


def test_revocacion_invalida_la_credencial_y_conserva_la_sesion(credential_app, tokens_emitidos):
    """Revocar elimina la huella sin cerrar la sesión del navegador."""
    app = credential_app
    client = _login(app, "api_owner")
    token = _extract_credential(client.post(CREDENTIAL_PATH, data={"accion": "emitir"}))
    browser = app.test_client()
    assert browser.post("/login", data={"usuario": "api_owner", "acceso": PASSWORD}).status_code == 302
    browser_token = tokens_emitidos[-1]
    with app.app_context():
        user = database.session.get(User, "api_owner")
        assert user is not None
        version_before = user.auth_version
    assert browser_token

    response = client.post(CREDENTIAL_PATH, data={"accion": "revocar"})
    assert response.status_code == 200
    assert token not in response.get_data(as_text=True)
    assert _api_status(app, token) == 401
    assert _credential_hash(app, "api_owner") is None
    # El JWT del navegador pertenece a otra huella y sigue vigente.
    assert _api_status(app, browser_token) == 200

    with app.app_context():
        user = database.session.get(User, "api_owner")
        assert user is not None
        assert user.auth_version == version_before

    # La sesión web sigue vigente: revocar la integración no expulsa al usuario.
    assert client.get(CREDENTIAL_PATH).status_code == 200


def test_usuario_inactivo_no_emite_ni_usa_credencial(credential_app):
    """Desactivar al usuario invalida la credencial y bloquea nuevas emisiones."""
    app = credential_app
    client = _login(app, "api_owner")
    token = _extract_credential(client.post(CREDENTIAL_PATH, data={"accion": "emitir"}))
    assert _api_status(app, token) == 200

    with app.app_context():
        user = database.session.get(User, "api_owner")
        assert user is not None
        user.active = False
        database.session.commit()

    assert _api_status(app, token) == 401
    blocked = client.post(CREDENTIAL_PATH, data={"accion": "emitir"})
    assert blocked.status_code == 302
    assert _credential_hash(app, "api_owner") == sha256(token.encode("utf-8")).hexdigest()


def test_alcance_de_compania_se_hereda_sin_ampliarse(credential_app):
    """La credencial conserva las compañías autorizadas y no revela otras."""
    app = credential_app

    local_page = _login(app, "api_owner").get(CREDENTIAL_PATH)
    assert local_page.status_code == 200
    local_html = local_page.get_data(as_text=True)
    assert f">{LOCAL_COMPANY}<" in local_html
    assert f">{FOREIGN_COMPANY}<" not in local_html

    foreign_page = _login(app, "api_foreign").get(CREDENTIAL_PATH)
    assert foreign_page.status_code == 200
    foreign_html = foreign_page.get_data(as_text=True)
    assert f">{FOREIGN_COMPANY}<" in foreign_html
    assert f">{LOCAL_COMPANY}<" not in foreign_html

    # Un usuario sin concesiones explícitas no puede obtener credencial.
    assert _login(app, "api_no_grants").get(CREDENTIAL_PATH).status_code == 403


def test_desktop_no_expone_la_interfaz_cloud(credential_app):
    """En modo escritorio la acción no existe y el perfil no la enlaza."""
    app = credential_app
    previous_mode = app.config.get("MODO_ESCRITORIO")
    client = _login(app, "api_owner")
    app.config["MODO_ESCRITORIO"] = True
    try:
        assert client.get(CREDENTIAL_PATH).status_code == 404
        profile = client.get(PROFILE_PATH)
        assert profile.status_code == 200
        assert CREDENTIAL_PATH not in profile.get_data(as_text=True)
    finally:
        app.config["MODO_ESCRITORIO"] = previous_mode


def test_accion_desconocida_no_emite_credencial(credential_app, tokens_emitidos):
    """Una acción fuera del contrato se rechaza sin emitir ni revocar nada."""
    app = credential_app
    client = _login(app, "api_owner")
    browser_token = tokens_emitidos[-1]
    with app.app_context():
        user = database.session.get(User, "api_owner")
        assert user is not None
        browser_hash = user.api_token_hash
        auth_version = user.auth_version
        assert user.api_credential_hash is None

    response = client.post(CREDENTIAL_PATH, data={"accion": "otra"})

    assert response.status_code == 400
    assert _credential_hash(app, "api_owner") is None
    assert _api_status(app, browser_token) == 200
    with app.app_context():
        user = database.session.get(User, "api_owner")
        assert user is not None
        assert (user.api_token_hash, user.auth_version) == (browser_hash, auth_version)
