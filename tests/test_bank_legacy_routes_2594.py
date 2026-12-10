# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: las rutas legacy retiradas de Bancos no se reintroducen.

El índice se publica en la ruta canónica del blueprint y la importación de
pronósticos usa el asistente compartido. Ninguna de las variantes retiradas
tiene consumidor en plantillas, JS o pruebas, por lo que no deben volver al
mapa de rutas.
"""

from __future__ import annotations

import pytest

ALIAS_LEGACY = (
    "/cash_management/caja",
    "/cash_management/tesoreria",
    "/cash_management/bancos",
    "/cash_management/cash",
)

ENDPOINTS_LEGACY = ("bancos.cash_forecast_entry_import",)


def test_el_indice_usa_solo_la_ruta_canonica(authenticated_client):
    """La portada responde en la ruta canónica y los alias fueron retirados."""
    client = authenticated_client("admin")

    assert client.get("/cash_management/").status_code == 200
    for alias in ALIAS_LEGACY:
        assert client.get(alias).status_code == 404, alias


@pytest.mark.parametrize("alias", ALIAS_LEGACY)
def test_los_alias_no_estan_registrados_en_el_mapa_de_rutas(alias, app):
    """El alias tampoco existe como regla, aunque se consulte sin sesión."""
    reglas = {rule.rule for rule in app.url_map.iter_rules()}
    assert alias not in reglas


@pytest.mark.parametrize("endpoint", ENDPOINTS_LEGACY)
def test_los_endpoints_legacy_no_estan_registrados(endpoint, app):
    """Las vistas superadas por sus equivalentes canónicas ya no existen."""
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert endpoint not in endpoints
