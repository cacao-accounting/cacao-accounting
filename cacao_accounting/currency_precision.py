# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Resolve currency precision from the configured currency catalog."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.numbers import MAX_CURRENCY_DECIMALS, quantize_money


class CurrencyPrecisionError(ValueError):
    """Raised when a currency has no usable configured decimal precision."""


def quantize_currency_amount(amount: Decimal, currency_code: str | None) -> Decimal:
    """Quantize a final monetary amount using its configured currency scale."""
    return quantize_money(amount, currency_decimals(currency_code))


def currency_amount_exceeds(amount: Decimal, limit: Decimal, currency_code: str | None) -> bool:
    """Compare two monetary amounts after quantizing them to their currency.

    La comparación exacta posterior a la cuantización impide que una tolerancia
    fija acepte sobreasignaciones en monedas de 0, 3 u 8 decimales.
    """
    try:
        return quantize_currency_amount(amount, currency_code) > quantize_currency_amount(limit, currency_code)
    except CurrencyPrecisionError:
        return amount > limit


def currency_amounts_differ(left: Decimal, right: Decimal, currency_code: str | None) -> bool:
    """Return whether two monetary amounts differ at their configured scale."""
    try:
        return quantize_currency_amount(left, currency_code) != quantize_currency_amount(right, currency_code)
    except CurrencyPrecisionError:
        return left != right


def currency_decimals(currency_code: str | None, *, default: int | None = None) -> int:
    """Return configured decimals, optionally using a presentation fallback.

    Posting callers omit ``default`` so missing currency configuration blocks
    financial writes. Presentation callers may supply a fallback for legacy
    display-only data.
    """
    code = str(currency_code or "").strip()
    if not code:
        return _fallback_or_raise(default, "Currency code is required")

    from cacao_accounting.database import Currency, database

    currency = database.session.execute(database.select(Currency).filter_by(code=code)).scalar_one_or_none()
    if currency is None or currency.decimals is None:
        return _fallback_or_raise(default, f"Currency {code} has no configured decimal precision")

    decimals = int(currency.decimals)
    if not 0 <= decimals <= MAX_CURRENCY_DECIMALS:
        raise CurrencyPrecisionError(f"Currency {code} decimals must be between 0 and {MAX_CURRENCY_DECIMALS}")
    return decimals


def _fallback_or_raise(default: int | None, message: str) -> int:
    """Use a bounded caller fallback or reject missing currency metadata."""
    if default is None:
        raise CurrencyPrecisionError(message)
    if not 0 <= default <= MAX_CURRENCY_DECIMALS:
        raise CurrencyPrecisionError("Default currency decimals are outside the supported range")
    return default
