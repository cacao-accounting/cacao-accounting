# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1324: el pronóstico de caja usa una moneda funcional explícita."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.bancos.cash_forecast_service import (
    CashForecastConversionError,
    get_base_amount,
    get_cash_forecast_matrix,
)
from cacao_accounting.database import CashForecast, CashForecastEntry, Currency, Entity, ExchangeRate, FiscalYear, database


def _company(currency: str | None) -> str:
    """Crea una compañía con la moneda funcional indicada."""
    suffix = uuid4().hex[:6]
    code = f"S{suffix}"
    database.session.add(
        Entity(
            code=code,
            name=f"Compañía {suffix}",
            company_name=f"Compañía {suffix} SA",
            tax_id=f"TAX-{suffix}",
            currency=currency,
            enabled=True,
        )
    )
    database.session.commit()
    return code


def _forecast(company: str) -> str:
    """Crea un pronóstico mensual para probar el resultado observable del servicio."""
    suffix = uuid4().hex[:6]
    fiscal_year = FiscalYear(
        entity=company,
        name=f"FY-{suffix}",
        year_start_date=date(2026, 1, 1),
        year_end_date=date(2026, 12, 31),
        is_closed=False,
    )
    database.session.add(fiscal_year)
    database.session.flush()
    forecast = CashForecast(
        company=company,
        version=f"Draft-{suffix}",
        fiscal_year_id=fiscal_year.id,
        periodicity="monthly",
        status="Draft",
    )
    database.session.add(forecast)
    database.session.commit()
    return forecast.id


def test_matriz_proyecta_en_moneda_funcional_configurada(entorno_contable_aislado):
    """La matriz usa la moneda funcional de la compañía, aunque no sea NIO."""
    app = entorno_contable_aislado.app
    with app.app_context():
        currency_code = f"U{uuid4().hex[:2].upper()}"
        database.session.add(Currency(code=currency_code, name="Moneda funcional", decimals=2, active=True, default=False))
        database.session.commit()
        company = _company(currency_code)
        forecast_id = _forecast(company)
        database.session.add(
            CashForecastEntry(
                forecast_id=forecast_id,
                type="Income",
                concept="Cobro en moneda funcional",
                currency=currency_code,
                amount=Decimal("125.00"),
                estimated_date=date(2026, 6, 15),
            )
        )
        database.session.commit()

        matrix = get_cash_forecast_matrix(company, forecast_id, today_date=date(2026, 5, 15))

        june = next(row for row in matrix if row["start_date"] == date(2026, 6, 1))
        assert june["manual_inflow"] == Decimal("125.00")
        assert june["manual_outflow"] == Decimal("0")
        assert june["projected_balance"] == Decimal("125.00")
        assert june["is_incomplete"] is False


def test_matriz_falla_si_falta_moneda_funcional(entorno_contable_aislado):
    """Sin moneda funcional configurada, la matriz falla en lugar de asumir NIO."""
    app = entorno_contable_aislado.app
    with app.app_context():
        company = _company(None)
        forecast_id = _forecast(company)

        with pytest.raises(CashForecastConversionError, match="moneda funcional configurada"):
            get_cash_forecast_matrix(company, forecast_id, today_date=date(2026, 5, 15))


def test_matriz_falla_si_moneda_funcional_esta_inactiva(entorno_contable_aislado):
    """La matriz no presenta saldos en una moneda funcional inactiva."""
    app = entorno_contable_aislado.app
    with app.app_context():
        database.session.add(Currency(code="ZZZ", name="Moneda inactiva", decimals=2, active=False, default=False))
        database.session.commit()
        company = _company("ZZZ")
        forecast_id = _forecast(company)

        with pytest.raises(CashForecastConversionError, match="no esta activa"):
            get_cash_forecast_matrix(company, forecast_id, today_date=date(2026, 5, 15))


def test_conversion_del_pronostico_valida_tasas_directas_inversas_y_ausentes(entorno_contable_aislado, monkeypatch):
    """El pronóstico acepta tasas válidas y rechaza tasas ausentes o inválidas."""
    app = entorno_contable_aislado.app
    with app.app_context():
        origin = f"O{uuid4().hex[:3].upper()}"
        destination = f"D{uuid4().hex[:3].upper()}"
        database.session.add_all(
            [
                Currency(code=origin, name="Moneda origen", decimals=2, active=True, default=False),
                Currency(code=destination, name="Moneda destino", decimals=2, active=True, default=False),
                ExchangeRate(
                    origin=destination,
                    destination=origin,
                    date=date(2026, 5, 1),
                    rate=Decimal("2"),
                ),
            ]
        )
        database.session.commit()

        assert get_base_amount(Decimal("100"), origin, origin, date(2026, 5, 15)) == Decimal("100")
        assert get_base_amount(Decimal("100"), origin, destination, date(2026, 5, 15)) == Decimal("50")
        with pytest.raises(CashForecastConversionError, match="tipo de cambio"):
            get_base_amount(Decimal("100"), origin, "MISSING", date(2026, 5, 15))

        database.session.add(
            ExchangeRate(
                origin=origin,
                destination=destination,
                date=date(2026, 5, 10),
                rate=Decimal("3"),
            )
        )
        database.session.commit()
        assert get_base_amount(Decimal("100"), origin, destination, date(2026, 5, 15)) == Decimal("300")

        # El CHECK del esquema impide persistir tasas no positivas (#2598);
        # se simula la lectura inválida para cubrir la guarda del servicio.
        from cacao_accounting.document_flow import currency_resolver

        monkeypatch.setattr(
            currency_resolver,
            "resolve_conversion_rate",
            lambda *args, **kwargs: (_ for _ in ()).throw(currency_resolver.InvalidConversionRateError("El tipo de cambio debe ser mayor que cero.")),
        )
        with pytest.raises(CashForecastConversionError, match="tipo de cambio"):
            get_base_amount(Decimal("100"), origin, destination, date(2026, 5, 15))
