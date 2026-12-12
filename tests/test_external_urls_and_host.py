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


def test_sin_url_publica_se_conserva_el_host_de_la_peticion(app):
    """Sin configuración explícita se mantiene el comportamiento histórico."""
    app.config.pop("PUBLIC_BASE_URL", None)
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
