# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Jos\u00e9 Moreno Reyes

"""Presentaci\u00f3n legible de cantidades en errores de stock (#2680)."""

from decimal import Decimal

import pytest

from cacao_accounting.inventario.service import InsufficientStockError
from cacao_accounting.numbers import format_decimal_plain


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("0E-9"), "0"),
        (Decimal("-0.000"), "0"),
        (Decimal("5.000000000"), "5"),
        (Decimal("1.250000000"), "1.25"),
        (Decimal("1E+9"), "1000000000"),
    ],
)
def test_format_decimal_plain_uses_significant_digits_without_exponents(value, expected):
    """La presentaci\u00f3n quita escala irrelevante y evita notaci\u00f3n cient\u00edfica."""
    assert format_decimal_plain(value) == expected


def test_insufficient_stock_message_formats_quantities_and_preserves_exact_values():
    """El mensaje es legible y el error conserva los decimales originales para integraciones."""
    available = Decimal("0E-9")
    required = Decimal("5.000000000")

    error = InsufficientStockError("ITEM-000001", "BDG-QA", available, required)

    assert str(error) == "Stock insuficiente para ITEM-000001 en BDG-QA: disponible 0, requerido 5."
    assert error.available is available
    assert error.required is required
