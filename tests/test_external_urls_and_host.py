# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Enlaces absolutos y Host confiable en despliegues Cloud."""

from __future__ import annotations

import pytest
from werkzeug.exceptions import SecurityError

from cacao_accounting.config import resolve_host
from cacao_accounting.external_urls import external_url


def test_la_url_publica_configurada_prevalece_sobre_el_host_de_la_peticion(app):
    """El enlace del correo no hereda un Host controlado por el cliente."""
    app.config["PUBLIC_BASE_URL"] = "https://erp.example.com"
    with app.test_request_context("/", base_url="http://evil.example"):
        assert external_url("login.inicio_sesion") == "https://erp.example.com/login"


def test_cloud_sin_url_publica_ni_hosts_confiables_rechaza_enlace(app):
    """Cloud no incluye tokens en enlaces construidos con un Host arbitrario."""
    app.config.pop("PUBLIC_BASE_URL", None)
    app.config["TRUSTED_HOSTS"] = None
    app.config["MODO_ESCRITORIO"] = False
    with app.test_request_context("/", base_url="http://evil.example"):
        with pytest.raises(RuntimeError):
            external_url("login.reset_password", token="synthetic-token")


def test_cloud_con_host_confiable_puede_construir_enlace(app):
    """Un Host expresamente permitido puede utilizarse para un enlace."""
    app.config.pop("PUBLIC_BASE_URL", None)
    app.config["TRUSTED_HOSTS"] = ["erp.example.com"]
    app.config["MODO_ESCRITORIO"] = False
    with app.test_request_context("/", base_url="https://erp.example.com"):
        assert external_url("login.inicio_sesion") == "https://erp.example.com/login"


def test_desktop_sin_url_publica_conserva_host_local(app):
    """El uso local de escritorio no requiere configuración Cloud."""
    app.config.pop("PUBLIC_BASE_URL", None)
    app.config["TRUSTED_HOSTS"] = None
    app.config["MODO_ESCRITORIO"] = True
    with app.test_request_context("/", base_url="http://localhost"):
        assert external_url("login.inicio_sesion") == "http://localhost/login"


def test_hosts_confiables_rechazan_una_cabecera_host_ajena(app):
    """Con TRUSTED_HOSTS configurado, un Host ajeno se rechaza al resolverlo."""
    from flask import request
    from werkzeug.test import EnvironBuilder

    app.config["TRUSTED_HOSTS"] = ["localhost"]
    contexto = app.request_context(EnvironBuilder(path="/ping", headers={"Host": "evil.example"}).get_environ())
    contexto.push()
    try:
        with pytest.raises(SecurityError):
            _ = request.host
    finally:
        contexto.pop()

    contexto = app.request_context(EnvironBuilder(path="/ping", headers={"Host": "localhost"}).get_environ())
    contexto.push()
    try:
        assert request.host == "localhost"
    finally:
        contexto.pop()


def test_escritorio_escucha_solo_en_loopback():
    """El servidor local de escritorio no se expone a la red."""
    assert resolve_host(None, desktop=True) == "127.0.0.1"
    assert resolve_host(None, desktop=False) == "0.0.0.0"
    assert resolve_host("192.0.2.10", desktop=True) == "192.0.2.10"
