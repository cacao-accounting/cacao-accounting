# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1866: la valuación de inventario rechaza una compañía inexistente."""

from __future__ import annotations

from html.parser import HTMLParser

from cacao_accounting.database import Entity, Modules, database

# pylint: disable=redefined-outer-name  # pytest inyecta las fixtures por argumento.

URL = "/settings/inventory-valuation"


def _enable_admin_module(app) -> None:
    """Habilita el módulo administrativo que el fixture base no siembra."""
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is None:
            database.session.add(Modules(module="admin", default=False, enabled=True))
        else:
            module.enabled = True
        database.session.commit()


class _SelectedCompanyOptions(HTMLParser):
    """Collect selected option values from the rendered company selector."""

    def __init__(self) -> None:
        super().__init__()
        self.values: list[str] = []
        self._reading_company_selector = False

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "select":
            self._reading_company_selector = dict(attrs).get("name") == "company"
            return
        if tag != "option" or not self._reading_company_selector:
            return
        attributes = dict(attrs)
        if "selected" in attributes:
            self.values.append(attributes.get("value") or "")

    def handle_endtag(self, tag) -> None:
        if tag == "select":
            self._reading_company_selector = False


def _selected_companies(body: str) -> list[str]:
    """Return the selected companies without depending on attribute ordering."""
    parser = _SelectedCompanyOptions()
    parser.feed(body)
    return parser.values


def test_get_con_compania_inexistente_redirige_a_una_valida(app, authenticated_client):
    """Un código desconocido no produce 500 y la pantalla sigue accesible."""
    _enable_admin_module(app)
    client = authenticated_client("admin")
    with app.app_context():
        primera = database.session.execute(database.select(Entity.code).order_by(Entity.code)).scalars().first()

    response = client.get(f"{URL}?company=NO_EXISTE")

    assert response.status_code == 302
    assert URL in response.headers["Location"]
    seguimiento = client.get(response.headers["Location"])
    assert seguimiento.status_code == 200
    body = seguimiento.get_data(as_text=True)
    assert _selected_companies(body) == [primera]
    assert "La compañía seleccionada no existe." in body


def test_get_con_compania_valida_la_preselecciona(app, authenticated_client):
    """Una compañía existente se conserva en la selección."""
    _enable_admin_module(app)
    client = authenticated_client("admin")

    response = client.get(f"{URL}?company=cacao")

    assert response.status_code == 200
    assert _selected_companies(response.get_data(as_text=True)) == ["cacao"]


def test_post_con_compania_inexistente_no_actualiza_ni_falla(app, authenticated_client):
    """El POST con compañía desconocida también se rechaza con control visible."""
    _enable_admin_module(app)
    client = authenticated_client("admin")
    with app.app_context():
        primera = database.session.execute(database.select(Entity.code).order_by(Entity.code)).scalars().first()
        metodos_antes = dict(database.session.execute(database.select(Entity.code, Entity.valuation_method)).all())

    response = client.post(f"{URL}?company=NO_EXISTE", data={"company": "NO_EXISTE", "valuation_method": "fifo"})

    assert response.status_code == 302
    seguimiento = client.get(response.headers["Location"])
    assert seguimiento.status_code == 200
    body = seguimiento.get_data(as_text=True)
    assert _selected_companies(body) == [primera]
    assert "La compañía seleccionada no existe." in body
    with app.app_context():
        metodos_despues = dict(database.session.execute(database.select(Entity.code, Entity.valuation_method)).all())
    assert metodos_despues == metodos_antes
