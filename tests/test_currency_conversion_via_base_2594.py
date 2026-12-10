# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: conversión canónica cruzada por la moneda funcional.

Verifica que la conversión entre dos monedas que solo tienen tasa contra la
moneda funcional se resuelve en el Currency Resolver y que la reposición de
caja chica consume ese resultado en lugar de calcularlo localmente.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.bancos.services import _petty_cash_replenishment_bank_amount
from cacao_accounting.database import Currency, ExchangeRate, database
from cacao_accounting.document_flow.currency_resolver import (
    MissingConversionRateError,
    convert_currency_amount_via_base,
)

FECHA = date(2026, 5, 15)


def _registrar_tasas_contra_moneda_funcional() -> None:
    """Deja solo tasas EUR -> NIO y USD -> NIO, sin par directo EUR/USD."""
    database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True))
    database.session.add_all(
        [
            ExchangeRate(origin="EUR", destination="NIO", rate=Decimal("40"), date=FECHA),
            ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36"), date=FECHA),
        ]
    )
    database.session.commit()


def test_conversion_via_base_usa_moneda_funcional_como_pivote(entorno_contable_aislado) -> None:
    """36 EUR se convierten a USD usando las tasas contra la moneda funcional."""
    with entorno_contable_aislado.app.app_context():
        _registrar_tasas_contra_moneda_funcional()

        assert convert_currency_amount_via_base(Decimal("36"), "EUR", "USD", "NIO", FECHA) == Decimal("40")
        assert convert_currency_amount_via_base(Decimal("10"), "USD", "NIO", "NIO", FECHA) == Decimal("360")


def test_conversion_via_base_exige_moneda_funcional(entorno_contable_aislado) -> None:
    """Sin moneda funcional la conversión falla cerrada en lugar de inferirla."""
    with entorno_contable_aislado.app.app_context():
        with pytest.raises(MissingConversionRateError):
            convert_currency_amount_via_base(Decimal("1"), "EUR", "USD", "", FECHA)


def test_conversion_via_base_falla_sin_tasa_del_origen(entorno_contable_aislado) -> None:
    """Si falta la tasa del origen contra la base no se inventa un importe."""
    with entorno_contable_aislado.app.app_context():
        _registrar_tasas_contra_moneda_funcional()

        with pytest.raises(MissingConversionRateError):
            convert_currency_amount_via_base(Decimal("1"), "GBP", "USD", "NIO", FECHA)


def test_reposicion_resuelve_tasa_cruzada_en_el_resolver(entorno_contable_aislado) -> None:
    """La reposición EUR -> banco USD usa la base NIO sin calcular la cruz localmente."""
    with entorno_contable_aislado.app.app_context():
        _registrar_tasas_contra_moneda_funcional()

        bank_amount, exchange_rate = _petty_cash_replenishment_bank_amount(
            Decimal("40"),
            "EUR",
            "USD",
            "NIO",
            FECHA,
        )

        assert bank_amount == Decimal("44.44")
        assert exchange_rate == Decimal("36")
