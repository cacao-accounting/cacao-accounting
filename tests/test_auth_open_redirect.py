# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""El parámetro ``next`` no puede convertir una redirección en abierta.

Cubre el cambio de compañía y los flujos de flujo de caja, que comparten el
mismo saneador. Los vectores incluyen las normalizaciones que hacen los
navegadores (barra invertida, tabuladores y saltos de línea) y sus variantes
codificadas una o dos veces.
"""

from __future__ import annotations

import pytest
from flask import url_for

from cacao_accounting.auth import _safe_redirect_target
from cacao_accounting.bancos.cash_forecast import _safe_next_url
from cacao_accounting.redirects import safe_internal_redirect_path

DESTINOS_INSEGUROS = [
    "//evil.example",
    "///evil.example",
    "/\\evil.example",
    "/%5cevil.example",
    "/%5C%5Cevil.example",
    "/%2f%2fevil.example",
    "/%2F%2Fevil.example",
    "/\t/evil.example",
    "/%09/evil.example",
    "/\n/evil.example",
    "/%0a/evil.example",
    "/%0d%0a//evil.example",
    "/%00//evil.example",
    "/%01/evil.example",
    "/%0b/evil.example",
    "/%0c/evil.example",
    "/%7f/evil.example",
    "/%c2%85evil.example",
    "https://evil.example",
    "http://evil.example/path",
    "javascript:alert(1)",
    "evil.example/path",
]

DESTINOS_INTERNOS = [
    "/",
    "/reports/account-movement?company=cacao",
    "/cash-forecast/ABC?company=cacao&period=2026-05",
    "/accounting/journal/01ABC",
    "/%2e%2e//evil.example",
    "/%252f%252fevil.example",
]


@pytest.mark.parametrize("target", DESTINOS_INSEGUROS)
def test_saneador_rechaza_destinos_externos_o_ambiguos(target):
    """El saneador compartido descarta todos los vectores de redirección abierta."""
    assert safe_internal_redirect_path(target) is None


@pytest.mark.parametrize("target", DESTINOS_INTERNOS)
def test_saneador_conserva_rutas_internas(target):
    """Una ruta del propio sitio se conserva sin reescribirse."""
    assert safe_internal_redirect_path(target) == target


@pytest.mark.parametrize("target", DESTINOS_INSEGUROS)
def test_cambio_de_compania_cae_al_inicio(app, target):
    """El cambio de compañía usa el inicio del dashboard ante un destino inseguro."""
    with app.test_request_context("/auth/company"):
        assert _safe_redirect_target(target) == url_for("cacao_app.pagina_inicio")


def test_cambio_de_compania_conserva_una_ruta_interna(app):
    """Una ruta interna normal sigue funcionando como destino."""
    with app.test_request_context("/auth/company"):
        assert _safe_redirect_target("/reports/account-movement?company=cacao") == ("/reports/account-movement?company=cacao")


@pytest.mark.parametrize("target", DESTINOS_INSEGUROS)
def test_flujo_de_caja_descarta_destinos_inseguros(target):
    """El flujo de caja no redirige fuera del sitio."""
    assert _safe_next_url(target) is None


@pytest.mark.parametrize("target", DESTINOS_INTERNOS)
def test_flujo_de_caja_conserva_rutas_internas(target):
    """El flujo de caja conserva las rutas internas válidas."""
    assert _safe_next_url(target) == target


def test_cambio_de_compania_http_no_redirige_fuera_del_sitio(authenticated_client):
    """La respuesta HTTP nunca envía un Location con autoridad externa."""
    client = authenticated_client("admin")

    response = client.get("/auth/company?company=cacao&next=/%09/evil.example")

    assert response.status_code in {301, 302, 303, 307, 308}
    location = response.headers["Location"]
    assert not location.startswith("//")
    assert "evil.example" not in location


def test_cambio_de_compania_http_conserva_destino_interno(authenticated_client):
    """Un destino interno válido se devuelve tal cual en el Location."""
    client = authenticated_client("admin")

    response = client.get("/auth/company?company=cacao&next=/reports/account-movement%3Fcompany%3Dcacao")

    assert response.status_code in {301, 302, 303, 307, 308}
    assert response.headers["Location"] == "/reports/account-movement?company=cacao"
