# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""QA1 #2613: _line_rate conserva la precisión para no crear residuos."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.compras.purchase_reconciliation_service import _line_rate
from cacao_accounting.numbers import quantize_scale


def test_line_rate_no_acumula_residuo_al_recomponer():
    """10.00 / 3 por tres unidades vuelve a 10.00 sin residuo artificial."""
    line = SimpleNamespace(qty_in_base_uom=Decimal("3"), amount=Decimal("10.00"))

    rate = _line_rate(line)

    assert rate == Decimal("10.00") / Decimal("3")
    assert rate.as_tuple().exponent < -8
    assert quantize_scale(rate * Decimal("3"), 2) == Decimal("10.00")
