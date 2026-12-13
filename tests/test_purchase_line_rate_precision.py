# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""QA1 #2613: _line_rate conserva la precisión para no crear residuos."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.compras.purchase_reconciliation_service import _detail_amount, _line_rate


def test_line_rate_no_acumula_residuo_al_recomponer():
    """10.00 / 3 por tres unidades vuelve a 10.00 sin residuo artificial."""
    line = SimpleNamespace(qty_in_base_uom=Decimal("3"), amount=Decimal("10.00"))

    rate = _line_rate(line)

    assert rate == Decimal("10.00") / Decimal("3")
    assert rate.as_tuple().exponent < -8


def test_detalle_cuantiza_a_la_precision_de_la_moneda_persistida():
    """El importe que se guarda en el detalle es 10.00 en NIO, no 9.99999999."""
    recompuesto = Decimal("3") * (Decimal("10.00") / Decimal("3"))

    assert _detail_amount(recompuesto, "NIO") == Decimal("10.00")
    # Sin moneda conocida se conserva el respaldo de la escala de columna.
    assert _detail_amount(Decimal("9.999999999999999999999999999"), None) == Decimal("10.00000000")
