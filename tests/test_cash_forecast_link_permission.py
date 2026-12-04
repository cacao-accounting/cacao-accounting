# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2025: los enlaces de pronósticos siguen el permiso efectivo de consulta.

La portada de bancos publica los enlaces a Flujo de Caja, Comparativo y
Entradas Manuales solo con ``acceso.consultar``. Un usuario con permiso de
reportes pero sin consulta no debe ver los enlaces, y la ruta tampoco puede
atenderlo; con consulta explícita, ambos deben funcionar.
"""

from __future__ import annotations

import os
from html.parser import HTMLParser
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from cacao_accounting.auth import proteger_passwd
from cacao_accounting.database import (
    Modules,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

RUTAS_PRONOSTICO = {
    "/cash_management/cash-forecast/list",
    "/cash_management/cash-forecast/compare",
    "/cash_management/cash-forecast/manual-entries",
}

pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="El pronóstico de caja no aplica en modo escritorio.",
)


class _LinkPathsParser(HTMLParser):
    """Collect destination paths of rendered links without relying on markup order."""

    def __init__(self) -> None:
        super().__init__()
        self.paths: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.paths.add(urlsplit(href).path)


def _forecast_link_paths(html: str) -> set[str]:
    """Return forecast route paths linked from the cash landing page."""
    parser = _LinkPathsParser()
    parser.feed(html)
    return parser.paths & RUTAS_PRONOSTICO


def _cash_viewer(app, *, consultar: bool, reportes: bool) -> tuple[str, int]:
    """Crea un usuario de solo lectura con los permisos de caja indicados."""
    suffix = uuid4().hex[:6]
    user_id = f"cash-forecast-{suffix}"
    with app.app_context():
        module_id = database.session.execute(database.select(Modules.id).filter_by(module="cash")).scalar_one()
        role = Roles(name=f"cash-forecast-{suffix}", note="Permisos de pronósticos")
        database.session.add(role)
        database.session.flush()
        user = User(
            id=user_id,
            user=user_id,
            name="Pronósticos de Caja",
            password=proteger_passwd("CashForecast-2026!"),
            classification="user",
            active=True,
            company="cacao",
        )
        database.session.add(user)
        database.session.flush()
        database.session.add_all(
            [
                RolesAccess(
                    rol_id=role.id,
                    module_id=module_id,
                    access=True,
                    view=consultar,
                    report=reportes,
                ),
                RolesUser(user_id=user_id, role_id=role.id, active=True),
                UserCompanyAccess(user_id=user_id, company_code="cacao"),
            ]
        )
        database.session.commit()
        return user_id, user.auth_version


def _client_for(app, user_id: str, auth_version: int):
    """Devuelve un cliente HTTP con la sesión del usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def test_forecast_links_and_route_require_consultar(entorno_contable):
    """Un rol con solo reportes no ve los enlaces ni accede a la ruta."""
    app = entorno_contable.app
    user_id, auth_version = _cash_viewer(app, consultar=False, reportes=True)
    client = _client_for(app, user_id, auth_version)

    portada = client.get("/cash_management/cash")
    assert portada.status_code == 200
    html = portada.get_data(as_text=True)
    assert _forecast_link_paths(html) == set()
    assert "Proyección de Flujo de Caja" in html

    for path in sorted(RUTAS_PRONOSTICO):
        respuesta = client.get(f"{path}?company=cacao")
        assert respuesta.status_code == 403


def test_forecast_links_and_route_available_with_consultar(entorno_contable):
    """El permiso de consulta publica los enlaces y habilita la ruta."""
    app = entorno_contable.app
    user_id, auth_version = _cash_viewer(app, consultar=True, reportes=False)
    client = _client_for(app, user_id, auth_version)

    portada = client.get("/cash_management/cash")
    assert portada.status_code == 200
    html = portada.get_data(as_text=True)
    assert _forecast_link_paths(html) == RUTAS_PRONOSTICO

    respuestas = {path: client.get(f"{path}?company=cacao") for path in sorted(RUTAS_PRONOSTICO)}
    assert all(respuesta.status_code == 200 for respuesta in respuestas.values())
    assert "Pronósticos de Flujo de Caja" in respuestas["/cash_management/cash-forecast/list"].get_data(as_text=True)
    assert "Comparación de Escenarios de Flujo de Caja" in respuestas["/cash_management/cash-forecast/compare"].get_data(
        as_text=True
    )
    assert "Forecast de Entradas manuales" in respuestas["/cash_management/cash-forecast/manual-entries"].get_data(
        as_text=True
    )
