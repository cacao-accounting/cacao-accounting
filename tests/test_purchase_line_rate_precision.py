# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""QA1 #2613: precisión de la conciliación sin residuos ni desalineación."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.compras.purchase_reconciliation_service import (
    _detail_amount,
    _line_rate,
    _matched_amount_total,
)
from cacao_accounting.database import PurchaseReconciliationItem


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


def test_cabecera_es_la_suma_de_los_detalles_cuantizados():
    """Tres detalles de 3.33 dan cabecera 9.99: nunca una cabecera desalineada."""
    items = [PurchaseReconciliationItem(matched_amount=Decimal("3.33")) for _ in range(3)]

    assert _matched_amount_total(items) == Decimal("9.99")
