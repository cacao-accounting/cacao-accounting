# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1084/#1257: forecast comparisons require an identical fiscal calendar."""

from __future__ import annotations

import os
from datetime import date
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from sqlalchemy import inspect

from cacao_accounting.bancos import cash_forecast_service
from cacao_accounting.database import CashForecast, FiscalYear, database


class _SelectOptionsParser(HTMLParser):
    """Collect option values for the named selector in a rendered form."""

    def __init__(self, select_name: str) -> None:
        super().__init__()
        self.select_name = select_name
        self.values: list[str] = []
        self._inside_target = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "select":
            self._inside_target = attributes.get("name") == self.select_name
        elif tag == "option" and self._inside_target:
            value = attributes.get("value")
            if value is not None:
                self.values.append(value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "select" and self._inside_target:
            self._inside_target = False


def _select_option_values(html: str, select_name: str) -> list[str]:
    """Extract option values from one semantic selector."""
    parser = _SelectOptionsParser(select_name)
    parser.feed(html)
    return parser.values


def _create_fiscal_year(company: str, name: str, year: int) -> FiscalYear:
    """Persist a fiscal year for an isolated forecast comparison."""
    fiscal_year = FiscalYear(
        entity=company,
        name=name,
        year_start_date=date(year, 1, 1),
        year_end_date=date(year, 12, 31),
        is_closed=False,
    )
    database.session.add(fiscal_year)
    database.session.flush()
    return fiscal_year


def _create_forecast(company: str, fiscal_year: FiscalYear, periodicity: str) -> CashForecast:
    """Persist one forecast with a unique version."""
    forecast = CashForecast(
        company=company,
        version=f"{periodicity}-{uuid4().hex[:8]}",
        fiscal_year_id=fiscal_year.id,
        periodicity=periodicity,
        status="Draft",
    )
    database.session.add(forecast)
    database.session.flush()
    return forecast


@pytest.mark.parametrize("mismatch", ["fiscal_year", "periodicity"])
def test_service_rejects_forecasts_with_incompatible_calendars(entorno_contable_aislado, monkeypatch, mismatch):
    """Calendar incompatibility is rejected before either forecast matrix is calculated."""
    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:8]
        fiscal_year = _create_fiscal_year("cacao", f"FY-A-{suffix}", 2026)
        other_year = _create_fiscal_year("cacao", f"FY-B-{suffix}", 2027) if mismatch == "fiscal_year" else fiscal_year
        base = _create_forecast("cacao", fiscal_year, "monthly")
        compared = _create_forecast(
            "cacao",
            other_year,
            "weekly" if mismatch == "periodicity" else "monthly",
        )
        database.session.commit()

        def unexpected_matrix(*_args, **_kwargs):
            raise AssertionError("Incompatible calendars must fail before calculating matrices.")

        monkeypatch.setattr(cash_forecast_service, "get_cash_forecast_matrix", unexpected_matrix)
        with pytest.raises(cash_forecast_service.CashForecastComparisonError, match="mismo año fiscal"):
            cash_forecast_service.get_forecast_comparison("cacao", base.id, compared.id)


def test_service_rejects_a_missing_matching_period_instead_of_using_zero(entorno_contable_aislado, monkeypatch):
    """A missing period match is an error, never an implicit zero balance."""
    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:8]
        fiscal_year = _create_fiscal_year("cacao", f"FY-{suffix}", 2026)
        base = _create_forecast("cacao", fiscal_year, "monthly")
        compared = _create_forecast("cacao", fiscal_year, "monthly")
        database.session.commit()
        matrices = iter(
            [
                [{"period": "January 2026", "projected_balance": 100, "manual_inflow": 20, "manual_outflow": 0}],
                [{"period": "February 2026", "projected_balance": 50, "manual_inflow": 0, "manual_outflow": 10}],
            ]
        )
        monkeypatch.setattr(cash_forecast_service, "get_cash_forecast_matrix", lambda *_args: next(matrices))

        with pytest.raises(cash_forecast_service.CashForecastComparisonError, match="período equivalente"):
            cash_forecast_service.get_forecast_comparison("cacao", base.id, compared.id)


def test_comparison_page_filters_incompatible_calendar_options(entorno_contable_aislado):
    """After selecting a base, the comparison selector offers only compatible calendars."""
    if os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}:
        pytest.skip("Forecast comparison is unavailable in desktop mode.")

    app = entorno_contable_aislado.app
    with app.app_context():
        suffix = uuid4().hex[:8]
        fiscal_year = _create_fiscal_year("cacao", f"FY-{suffix}", 2026)
        other_year = _create_fiscal_year("cacao", f"FY-OTHER-{suffix}", 2027)
        base = _create_forecast("cacao", fiscal_year, "monthly")
        compatible = _create_forecast("cacao", fiscal_year, "monthly")
        wrong_year = _create_forecast("cacao", other_year, "monthly")
        wrong_periodicity = _create_forecast("cacao", fiscal_year, "weekly")
        base_id = base.id
        compatible_id = compatible.id
        wrong_year_id = wrong_year.id
        wrong_periodicity_id = wrong_periodicity.id
        database.session.commit()
        admin_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    response = client.get(f"/cash_management/cash-forecast/compare?company=cacao&base_id={base_id}")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    compare_options = _select_option_values(html, "compare_id")
    assert compatible_id in compare_options
    assert wrong_year_id not in compare_options
    assert wrong_periodicity_id not in compare_options


def test_comparison_page_displays_incompatibility_for_tampered_request(entorno_contable_aislado):
    """The route rejects an incompatible ID pair even when submitted outside the filtered selector."""
    if os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}:
        pytest.skip("Forecast comparison is unavailable in desktop mode.")

    app = entorno_contable_aislado.app
    with app.app_context():
        suffix = uuid4().hex[:8]
        fiscal_year = _create_fiscal_year("cacao", f"FY-{suffix}", 2026)
        other_year = _create_fiscal_year("cacao", f"FY-OTHER-{suffix}", 2027)
        base = _create_forecast("cacao", fiscal_year, "monthly")
        compared = _create_forecast("cacao", other_year, "monthly")
        base_id = base.id
        compared_id = compared.id
        database.session.commit()
        admin_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    response = client.get(f"/cash_management/cash-forecast/compare?company=cacao&base_id={base_id}&compare_id={compared_id}")

    assert response.status_code == 200
    assert "Solo se pueden comparar pronósticos del mismo año fiscal y la misma periodicidad." in response.get_data(
        as_text=True
    )
    assert "January 2026" not in response.get_data(as_text=True)
