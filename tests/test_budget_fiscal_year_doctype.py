# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1977: los selectores de año fiscal usan el doctype registrado.

Las plantillas de presupuesto declaraban ``fiscal_year``, que no existe en el
registro de search-select; el doctype autorizado para contabilidad es
``fiscal_year_id``. La regresión cubre alta, reporte y el endpoint real.
"""

from __future__ import annotations

import os
import re
from datetime import date
from html.parser import HTMLParser
from uuid import uuid4

import pytest

from cacao_accounting.database import Book, Entity, FiscalYear, User, UserCompanyAccess, database

DESKTOP = os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}


class _SmartSelectConfigs(HTMLParser):
    """Collect the public name/doctype pairs configured in rendered selectors."""

    def __init__(self) -> None:
        super().__init__()
        self.configs: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "div":
            return
        data = dict(attrs).get("x-data", "")
        if data is None or "smartSelect" not in data:
            return
        name = re.search(r'\bname:\s*"([^"]+)"', data)
        doctype = re.search(r'\bdoctype:\s*"([^"]+)"', data)
        if name and doctype:
            self.configs.append((name.group(1), doctype.group(1)))


def _assert_doctype_valido(cuerpo: str) -> None:
    """The fiscal-year field uses the registered search-select API doctype."""
    parser = _SmartSelectConfigs()
    parser.feed(cuerpo)
    fiscal_year_configs = [doctype for name, doctype in parser.configs if name == "fiscal_year_id"]
    assert fiscal_year_configs == ["fiscal_year_id"]


def _assert_budget_book_doctype(cuerpo: str) -> None:
    """The budget ledger selector submits a Book primary key for service validation."""
    parser = _SmartSelectConfigs()
    parser.feed(cuerpo)
    budget_book_configs = [doctype for name, doctype in parser.configs if name == "ledger_id"]
    assert budget_book_configs == ["book_id"]


@pytest.mark.skipif(DESKTOP, reason="El formulario de presupuesto no aplica en modo escritorio.")
def test_alta_de_presupuesto_usa_el_doctype_registrado(app, authenticated_client, entorno_contable):
    """The create form configures its fiscal-year selector for the registered API."""
    del entorno_contable
    response = authenticated_client("admin").get("/accounting/presupuestos/new")

    assert response.status_code == 200
    cuerpo = response.get_data(as_text=True)
    _assert_doctype_valido(cuerpo)
    _assert_budget_book_doctype(cuerpo)


@pytest.mark.skipif(DESKTOP, reason="El reporte de presupuesto no aplica en modo escritorio.")
def test_reporte_real_vs_presupuesto_usa_el_doctype_registrado(app, authenticated_client, entorno_contable):
    """El filtro del reporte usa el mismo doctype registrado."""
    del entorno_contable
    response = authenticated_client("admin").get("/accounting/presupuestos/report/real-vs-budget?company=cacao")

    assert response.status_code == 200
    _assert_doctype_valido(response.get_data(as_text=True))
    _assert_budget_book_doctype(response.get_data(as_text=True))


def test_budget_book_search_select_returns_book_primary_key(app, authenticated_client, entorno_contable):
    """The budget selector API returns the ID expected by BudgetService."""
    del entorno_contable
    with app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao")).scalars().first()
        assert book is not None

    response = authenticated_client("admin").get(
        "/api/search-select",
        query_string={"doctype": "book_id", "company": "cacao", "q": book.code},
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["doctype"] == "book_id"
    assert any(option["value"] == book.id for option in payload["results"])


def test_search_select_fiscal_year_aisla_compania(app, authenticated_client, entorno_contable):
    """El selector devuelve los años de la compañía consultada y excluye los ajenos."""
    del entorno_contable
    sufijo = uuid4().hex[:6]
    codigo = f"B{sufijo}"
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        database.session.add(
            Entity(
                code=codigo,
                name="Beta",
                company_name=f"Beta {sufijo}",
                tax_id=f"T-{sufijo}",
                currency="NIO",
                enabled=True,
            )
        )
        database.session.flush()
        database.session.add(
            FiscalYear(
                id=f"FY-{sufijo}",
                entity=codigo,
                name="2099",
                year_start_date=date(2099, 1, 1),
                year_end_date=date(2099, 12, 31),
                is_closed=False,
            )
        )
        database.session.add(UserCompanyAccess(user_id=admin.id, company_code=codigo))
        database.session.commit()

    client = authenticated_client("admin")
    try:
        cacao = client.get(
            "/api/search-select",
            query_string={"doctype": "fiscal_year_id", "company": "cacao", "q": "20"},
        )
        beta = client.get(
            "/api/search-select",
            query_string={"doctype": "fiscal_year_id", "company": codigo, "q": "20"},
        )

        assert cacao.status_code == 200
        assert beta.status_code == 200
        cacao_payload = cacao.get_json()
        beta_payload = beta.get_json()
        assert cacao_payload["doctype"] == beta_payload["doctype"] == "fiscal_year_id"
        cacao_years = {option["label"] for option in cacao_payload["results"]}
        beta_years = {option["label"] for option in beta_payload["results"]}
        assert "2026" in cacao_years
        assert "2099" not in cacao_years
        assert "2099" in beta_years
        assert "2026" not in beta_years
    finally:
        with app.app_context():
            anio = database.session.get(FiscalYear, f"FY-{sufijo}")
            if anio is not None:
                database.session.delete(anio)
            database.session.execute(database.delete(UserCompanyAccess).where(UserCompanyAccess.company_code == codigo))
            entidad = database.session.get(Entity, codigo)
            if entidad is not None:
                database.session.delete(entidad)
            database.session.commit()
