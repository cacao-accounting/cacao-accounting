# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1951: un rechazo del pronóstico conserva los datos enviados."""

from __future__ import annotations

import os
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.database import CashForecast, FiscalYear, database

pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="El pronóstico de caja no aplica en modo escritorio.",
)


class _SubmittedFormParser(HTMLParser):
    """Collect submitted values rendered by the forecast creation form."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.inputs: dict[str, str] = {}
        self.selected_options: dict[str, str] = {}
        self.textareas: dict[str, str] = {}
        self._select_name: str | None = None
        self._textarea_name: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "input" and attributes.get("name"):
            self.inputs[attributes["name"]] = attributes.get("value", "") or ""
        elif tag == "select":
            self._select_name = attributes.get("name")
        elif tag == "option" and self._select_name and "selected" in attributes:
            self.selected_options[self._select_name] = attributes.get("value", "") or ""
        elif tag == "textarea" and attributes.get("name"):
            self._textarea_name = attributes["name"]
            self.textareas[self._textarea_name] = ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self._select_name = None
        elif tag == "textarea":
            self._textarea_name = None

    def handle_data(self, data: str) -> None:
        if self._textarea_name:
            self.textareas[self._textarea_name] += data


def test_rechazo_conserva_datos_y_no_persiste_duplicado(app, authenticated_client, entorno_contable):
    """Una versión duplicada vuelve con los valores y selección enviados."""
    version = f"Q3-{uuid4().hex[:8]}"
    fiscal_year_id = inspect(entorno_contable.fiscal_year).identity[0]
    with app.app_context():
        fiscal_year = database.session.get(FiscalYear, fiscal_year_id)
        assert fiscal_year is not None
        existing = CashForecast(
            version=version,
            description="Versión previa",
            fiscal_year_id=fiscal_year_id,
            company="cacao",
            periodicity="monthly",
            status="Draft",
        )
        database.session.add(existing)
        database.session.commit()
        existing_id = existing.id
    datos = {
        "company": "cacao",
        "fiscal_year_id": fiscal_year_id,
        "version": version,
        "description": "Escenario pesimista",
        "periodicity": "weekly",
    }

    try:
        respuesta = authenticated_client("admin").post("/cash_management/cash-forecast/new", data=datos)

        assert respuesta.status_code == 200
        html = respuesta.get_data(as_text=True)
        assert "ya existe para este año fiscal" in html
        form = _SubmittedFormParser()
        form.feed(html)
        assert form.inputs["version"] == version
        assert form.inputs["company"] == "cacao"
        assert form.textareas["description"] == "Escenario pesimista"
        assert form.selected_options["fiscal_year_id"] == str(fiscal_year_id)
        assert form.selected_options["periodicity"] == "weekly"
        with app.app_context():
            matches = (
                database.session.execute(
                    database.select(CashForecast).filter_by(company="cacao", fiscal_year_id=fiscal_year_id, version=version)
                )
                .scalars()
                .all()
            )
            assert len(matches) == 1
            assert matches[0].id == existing_id
            assert matches[0].description == "Versión previa"
    finally:
        with app.app_context():
            database.session.execute(
                database.delete(CashForecast).filter_by(company="cacao", fiscal_year_id=fiscal_year_id, version=version)
            )
            database.session.commit()
