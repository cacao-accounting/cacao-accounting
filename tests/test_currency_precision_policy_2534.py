# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regression coverage for configured currency precision in issue #2534."""

from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.numbers import money_quantum, quantize_money
from cacao_accounting.contabilidad.posting_service import _to_company_currency
from cacao_accounting.currency_precision import CurrencyPrecisionError, currency_decimals, quantize_currency_amount
from cacao_accounting.database import Currency, database


@pytest.mark.parametrize(
    ("decimals", "expected"),
    [(0, "1"), (2, "0.01"), (3, "0.001"), (8, "0.00000001")],
)
def test_quantum_uses_configured_currency_decimals(decimals: int, expected: str) -> None:
    """The currency, not the source amount scale, defines its final quantum."""
    assert money_quantum(decimals) == Decimal(expected)


@pytest.mark.parametrize(
    ("amount", "decimals", "expected"),
    [
        ("12.345678", 0, "12"),
        ("12.345678", 2, "12.35"),
        ("12.345678", 3, "12.346"),
        ("12.345678", 8, "12.34567800"),
        ("0.0049", 2, "0.00"),
        ("-0.0051", 2, "-0.01"),
        ("1.005", 2, "1.00"),
        ("1.015", 2, "1.02"),
        ("0.125", 2, "0.12"),
    ],
)
def test_final_amount_quantizes_in_destination_currency(amount: str, decimals: int, expected: str) -> None:
    """Positive, negative, and sub-unit values follow the destination currency."""
    assert quantize_money(Decimal(amount), decimals) == Decimal(expected)


@pytest.mark.parametrize("decimals", [-1, 9])
def test_quantum_rejects_unsupported_currency_precision(decimals: int) -> None:
    """Invalid currency precision fails explicitly instead of silently clamping."""
    with pytest.raises(ValueError, match="currency_decimals"):
        money_quantum(decimals)


@pytest.mark.parametrize("decimals", [True, False, 2.5, "2", None])
def test_quantum_rejects_non_integer_precision(decimals: object) -> None:
    """Booleans and non-integer scales never reach Decimal.scaleb silently."""
    with pytest.raises(ValueError, match="currency_decimals"):
        money_quantum(decimals)


@pytest.mark.parametrize(
    ("decimals", "amount", "expected"),
    [
        (0, "1.5", "2"),
        (2, "1.235", "1.24"),
        (3, "1.2346", "1.235"),
        (8, "1.123456789", "1.12345679"),
    ],
)
def test_company_conversion_quantizes_only_in_configured_destination_currency(
    entorno_contable_aislado, decimals: int, amount: str, expected: str
) -> None:
    """Posting conversion rounds to the configured destination's unit."""
    env = entorno_contable_aislado
    currency_code = f"T{decimals}{uuid4().hex[:5].upper()}"
    with env.app.app_context():
        database.session.add(Currency(code=currency_code, name="Moneda de precisión", decimals=decimals, active=True))
        database.session.flush()
        assert _to_company_currency(Decimal(amount), Decimal("1"), currency_code) == Decimal(expected)
        assert quantize_currency_amount(Decimal(amount), currency_code) == Decimal(expected)


def test_currency_precision_fallback_is_opt_in_and_invalid_configuration_fails(entorno_contable_aislado) -> None:
    """Missing currency setup blocks posting unless a presentation fallback is requested."""
    env = entorno_contable_aislado
    with env.app.app_context():
        assert currency_decimals(None, default=2) == 2
        with pytest.raises(CurrencyPrecisionError, match="Currency code is required"):
            currency_decimals(None)
        missing_precision_code = f"M{uuid4().hex[:6].upper()}"
        database.session.add(Currency(code=missing_precision_code, name="Sin precisión", decimals=None, active=True))
        database.session.flush()
        with pytest.raises(CurrencyPrecisionError, match="no configured decimal precision"):
            currency_decimals(missing_precision_code)
        invalid_precision_code = f"I{uuid4().hex[:6].upper()}"
        database.session.add(Currency(code=invalid_precision_code, name="Precisión inválida", decimals=9, active=True))
        database.session.flush()
        with pytest.raises(CurrencyPrecisionError, match="between 0 and 8"):
            currency_decimals(invalid_precision_code, default=2)
        with pytest.raises(CurrencyPrecisionError, match="outside the supported range"):
            currency_decimals("MISSING", default=9)
