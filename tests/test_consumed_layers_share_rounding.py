# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Reconciliación de los shares serializados en consumed_layers."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.contabilidad.posting_service import _quantized_shares
from cacao_accounting.numbers import quantize_scale


def test_los_shares_cuantizados_conservan_la_suma_original():
    """El último share absorbe el residuo para no romper la reconciliación."""
    shares = {"capa-a": Decimal("1") / Decimal("3"), "capa-b": Decimal("2") / Decimal("3")}

    serialized = _quantized_shares(shares)

    total = sum((Decimal(value) for value in serialized.values()), Decimal("0"))
    assert total == quantize_scale(Decimal("1"), 8)
    assert all(Decimal(value).as_tuple().exponent >= -8 for value in serialized.values())


def test_los_shares_cuantizados_reparten_un_valor_no_divisible():
    """Un prorrateo 100/107 se persiste sin perder el total."""
    shares = {
        "cuenta-1": Decimal("100") * Decimal("1") / Decimal("107"),
        "cuenta-2": Decimal("100") * Decimal("2") / Decimal("107"),
    }

    serialized = _quantized_shares(shares)

    total = sum((Decimal(value) for value in serialized.values()), Decimal("0"))
    assert total == quantize_scale(Decimal("300") / Decimal("107"), 8)
