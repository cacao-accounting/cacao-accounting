# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2016: el formulario de pronóstico recarga años fiscales por compañía."""

from __future__ import annotations

import os
from datetime import date
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.database import FiscalYear, UserCompanyAccess, database

pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="El pronóstico de caja no aplica en modo escritorio.",
)


class _FiscalYearOptionsParser(HTMLParser):
    """Collect option values from the fiscal-year selector only."""

    def __init__(self) -> None:
        super().__init__()
        self.values: list[str] = []
        self._inside_selector = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "select":
            self._inside_selector = attributes.get("name") == "fiscal_year_id"
        elif tag == "option" and self._inside_selector:
            value = attributes.get("value")
            if value is not None:
                self.values.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "select" and self._inside_selector:
            self._inside_selector = False


def _fiscal_year_values(html: str) -> list[str]:
    """Return fiscal-year option values from the rendered selector."""
    parser = _FiscalYearOptionsParser()
    parser.feed(html)
    return parser.values


def test_el_selector_de_anio_fiscal_sigue_a_la_compania(app, entorno_contable, reference_users, authenticated_client):
    """Cada compañía ofrece solo sus propios años fiscales."""
    del entorno_contable
    admin_id = str(reference_users["admin"].id)
    sufijo = uuid4().hex[:6]
    with app.app_context():
        anio = FiscalYear(
            entity="alpha",
            name=f"ALPHA-{sufijo}",
            year_start_date=date(2027, 1, 1),
            year_end_date=date(2027, 12, 31),
            is_closed=False,
        )
        database.session.add(anio)
        acceso = database.session.execute(
            select(UserCompanyAccess).filter_by(user_id=admin_id, company_code="alpha")
        ).scalar_one_or_none()
        acceso_agregado = acceso is None
        if acceso_agregado:
            database.session.add(UserCompanyAccess(user_id=admin_id, company_code="alpha"))
        database.session.commit()
        anio_id = anio.id

    try:
        client = authenticated_client("admin")
        cacao = client.get("/cash_management/cash-forecast/new?company=cacao")
        alpha = client.get("/cash_management/cash-forecast/new?company=alpha")

        assert cacao.status_code == 200
        assert alpha.status_code == 200
        cuerpo_cacao = cacao.get_data(as_text=True)
        cuerpo_alpha = alpha.get_data(as_text=True)
        assert "FY2026" in _fiscal_year_values(cuerpo_cacao)
        assert anio_id not in _fiscal_year_values(cuerpo_cacao)
        assert anio_id in _fiscal_year_values(cuerpo_alpha)
        assert "FY2026" not in _fiscal_year_values(cuerpo_alpha)
        assert 'name="company" value="alpha"' in cuerpo_alpha
    finally:
        with app.app_context():
            anio = database.session.get(FiscalYear, anio_id)
            if anio is not None:
                database.session.delete(anio)
            if acceso_agregado:
                database.session.execute(
                    database.delete(UserCompanyAccess).where(
                        UserCompanyAccess.user_id == admin_id, UserCompanyAccess.company_code == "alpha"
                    )
                )
            database.session.commit()
