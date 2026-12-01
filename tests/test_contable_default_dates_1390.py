# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1390: las fechas contables predeterminadas usan el día calendario resuelto.

El helper ``cacaoLocalIsoDate()`` calcula el día en la zona configurada
(usuario → compañía → sistema, #1514). Este contrato fija que cada pantalla
que proponía una fecha con ``toISOString().slice(0, 10)`` consuma el helper y
no vuelva a introducir el cálculo en UTC.
"""

from __future__ import annotations

from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]

PANTALLAS_CON_FECHA_PREDETERMINADA = (
    "cacao_accounting/bancos/templates/bancos/pago_nuevo.html",
    "cacao_accounting/bancos/templates/bancos/nota_nueva.html",
    "cacao_accounting/bancos/templates/bancos/transferencia_nueva.html",
    "cacao_accounting/bancos/templates/bancos/conciliacion_facturas_pagos.html",
    "cacao_accounting/inventario/templates/inventario/stock_reconciliation_nuevo.html",
    "cacao_accounting/contabilidad/templates/contabilidad/journal_nuevo.html",
    "cacao_accounting/contabilidad/templates/contabilidad/recurring_journal_nuevo.html",
    "cacao_accounting/static/js/transaction-form.js",
)


@pytest.mark.parametrize("ruta", PANTALLAS_CON_FECHA_PREDETERMINADA)
def test_pantalla_calcula_la_fecha_con_el_helper_de_zona(ruta: str) -> None:
    """Cada pantalla usa el helper y no reintroduce el cálculo en UTC."""
    contenido = (RAIZ / ruta).read_text(encoding="utf-8")
    assert "cacaoLocalIsoDate" in contenido
    if ruta.endswith(".html"):
        assert "cacaoLocalIsoDate(" in contenido
    assert "toISOString().slice(0, 10)" not in contenido
