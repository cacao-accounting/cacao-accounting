# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""QA1 #2613: precisión de la conciliación sin residuos ni desalineación."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from cacao_accounting.compras.purchase_reconciliation_service import (
    _aligned_detail_amounts,
    _detail_amount,
    _line_rate,
)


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


def test_el_ultimo_detalle_absorbe_la_diferencia_de_redondeo():
    """Tres detalles de 3.33 se ajustan a 3.34 en el último para cuadrar con 10.00."""
    amounts = [Decimal("3.33"), Decimal("3.33"), Decimal("3.33")]

    aligned = _aligned_detail_amounts(amounts, Decimal("10.00"))

    assert aligned == [Decimal("3.33"), Decimal("3.33"), Decimal("3.34")]
    assert sum(aligned, Decimal("0")) == Decimal("10.00")
    # Sin diferencia no se altera nada.
    assert _aligned_detail_amounts(amounts, Decimal("9.99")) == amounts


def test_residuo_negativo_no_vuelve_negativo_un_detalle_cero():
    """Una diferencia negativa se absorbe en líneas positivas disponibles."""
    amounts = [Decimal("3.34"), Decimal("3.34"), Decimal("0.00")]

    aligned = _aligned_detail_amounts(amounts, Decimal("6.67"))

    assert aligned == [Decimal("3.34"), Decimal("3.33"), Decimal("0.00")]
    assert all(amount >= 0 for amount in aligned)
    assert sum(aligned, Decimal("0")) == Decimal("6.67")


def test_residuo_en_credito_conserva_signo_negativo():
    """Los importes de crédito permanecen negativos tras distribuir el residuo."""
    amounts = [Decimal("-3.34"), Decimal("-3.34"), Decimal("0.00")]

    aligned = _aligned_detail_amounts(amounts, Decimal("-6.67"))

    assert aligned == [Decimal("-3.34"), Decimal("-3.33"), Decimal("0.00")]
    assert all(amount <= 0 for amount in aligned)
    assert sum(aligned, Decimal("0")) == Decimal("-6.67")
