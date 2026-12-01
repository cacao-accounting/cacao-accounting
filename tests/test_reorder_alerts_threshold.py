# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1587: min_stock_qty es el único umbral canónico de reposición."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.database import Item, StockBin, Warehouse, database
from cacao_accounting.reportes.services import OperationalReportFilters, get_reorder_alerts


def _crear_articulo(entorno, codigo: str, *, reorder, minimo, cantidad: str) -> None:
    with entorno.app.app_context():
        bodega = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        database.session.add(
            Item(
                code=codigo,
                name=f"Artículo {codigo}",
                item_type="goods",
                is_stock_item=True,
                default_uom="UND",
                reorder_level=None if reorder is None else Decimal(reorder),
                min_stock_qty=None if minimo is None else Decimal(minimo),
            )
        )
        database.session.flush()
        database.session.add(
            StockBin(
                company="cacao",
                item_code=codigo,
                warehouse=bodega.code,
                actual_qty=Decimal(cantidad),
                stock_value=Decimal(cantidad) * Decimal("10"),
            )
        )
        database.session.commit()


def _alertas(entorno):
    with entorno.app.app_context():
        return get_reorder_alerts(OperationalReportFilters(company="cacao"))


def test_minimo_dispara_aunque_reorder_level_sea_menor(entorno_contable_aislado):
    """Con stock bajo el mínimo, el reorder_level legado no oculta la alerta."""
    _crear_articulo(entorno_contable_aislado, "ART-BOTH-1587", reorder="5", minimo="10", cantidad="8")

    alertas = _alertas(entorno_contable_aislado)
    fila = next(fila for fila in alertas.rows if fila.values["item_code"] == "ART-BOTH-1587")

    assert fila.values["min_stock_qty"] == Decimal("10")
    assert fila.values["shortage_qty"] == Decimal("2")


def test_reorder_level_no_dispara_por_si_solo(entorno_contable_aislado):
    """Sin mínimo, el campo legado no genera alertas ni resultados."""
    _crear_articulo(entorno_contable_aislado, "ART-REORDER-1587", reorder="20", minimo=None, cantidad="8")

    alertas = _alertas(entorno_contable_aislado)

    assert all(fila.values["item_code"] != "ART-REORDER-1587" for fila in alertas.rows)


def test_cantidad_igual_al_minimo_alerta_con_faltante_cero(entorno_contable_aislado):
    """El umbral exacto se considera alcanzado y el faltante es cero."""
    _crear_articulo(entorno_contable_aislado, "ART-EQ-1587", reorder=None, minimo="10", cantidad="10")

    alertas = _alertas(entorno_contable_aislado)
    fila = next(fila for fila in alertas.rows if fila.values["item_code"] == "ART-EQ-1587")

    assert fila.values["min_stock_qty"] == Decimal("10")
    assert fila.values["shortage_qty"] == Decimal("0")


def test_stock_sobre_el_minimo_no_alerta(entorno_contable_aislado):
    """Un stock superior al mínimo queda fuera del reporte."""
    _crear_articulo(entorno_contable_aislado, "ART-HIGH-1587", reorder="20", minimo="10", cantidad="12")

    alertas = _alertas(entorno_contable_aislado)

    assert all(fila.values["item_code"] != "ART-HIGH-1587" for fila in alertas.rows)
