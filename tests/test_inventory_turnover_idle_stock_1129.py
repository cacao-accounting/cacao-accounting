# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1129: la rotación muestra inventario inmovil con existencia en el rango."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.database import Item, StockLedgerEntry, Warehouse, database
from cacao_accounting.reportes.services import OperationalReportFilters, get_inventory_turnover


def _stock_entry(item_code: str, warehouse: str, posting_date: date, qty: str) -> None:
    database.session.add(
        StockLedgerEntry(
            company="cacao",
            item_code=item_code,
            warehouse=warehouse,
            posting_date=posting_date,
            qty_change=Decimal(qty),
            stock_value_difference=Decimal(qty) * Decimal("10"),
            voucher_type="stock_entry",
            voucher_id=f"TURNOVER-{item_code}-{posting_date.isoformat()}-{qty}",
        )
    )


def test_rotacion_incluye_existencia_sin_movimientos_en_el_rango(entorno_contable_aislado):
    """Un articulo con existencia inicial y sin salidas aparece con rotacion cero."""
    app = entorno_contable_aislado.app
    with app.app_context():
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        database.session.add_all(
            [
                Item(
                    code="ART-IDLE-1129",
                    name="Articulo inmovil 1129",
                    item_type="goods",
                    is_stock_item=True,
                    default_uom="UND",
                ),
                Item(
                    code="ART-ZERO-1129",
                    name="Articulo sin existencia 1129",
                    item_type="goods",
                    is_stock_item=True,
                    default_uom="UND",
                ),
            ]
        )
        _stock_entry("ART-IDLE-1129", warehouse.code, date(2026, 4, 1), "10")
        _stock_entry("ART-ZERO-1129", warehouse.code, date(2026, 4, 1), "5")
        _stock_entry("ART-ZERO-1129", warehouse.code, date(2026, 4, 2), "-5")
        database.session.commit()

        reporte = get_inventory_turnover(
            OperationalReportFilters(company="cacao", date_from=date(2026, 6, 1), date_to=date(2026, 6, 30))
        )

    filas = {fila.values["item_code"]: fila.values for fila in reporte.rows}
    assert filas["ART-IDLE-1129"]["outgoing_qty"] == Decimal("0")
    assert filas["ART-IDLE-1129"]["average_stock_qty"] == Decimal("10")
    assert filas["ART-IDLE-1129"]["turnover_ratio"] == Decimal("0")
    assert "ART-ZERO-1129" not in filas


def test_rotacion_conserva_salidas_del_rango(entorno_contable_aislado):
    """La inclusion de inventario inmovil no altera las salidas ya medidas."""
    app = entorno_contable_aislado.app
    with app.app_context():
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        database.session.add(
            Item(
                code="ART-MOVE-1129",
                name="Articulo con salida 1129",
                item_type="goods",
                is_stock_item=True,
                default_uom="UND",
            )
        )
        _stock_entry("ART-MOVE-1129", warehouse.code, date(2026, 4, 1), "10")
        _stock_entry("ART-MOVE-1129", warehouse.code, date(2026, 6, 10), "-4")
        database.session.commit()

        reporte = get_inventory_turnover(
            OperationalReportFilters(company="cacao", date_from=date(2026, 6, 1), date_to=date(2026, 6, 30))
        )

    fila = next(fila.values for fila in reporte.rows if fila.values["item_code"] == "ART-MOVE-1129")
    assert fila["outgoing_qty"] == Decimal("4")
    assert fila["average_stock_qty"] == Decimal("7.2")


def test_rotacion_pondera_saldo_por_dias(entorno_contable_aislado):
    """Un movimiento al final del mes no domina el promedio de todo el rango."""
    app = entorno_contable_aislado.app
    with app.app_context():
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        database.session.add(
            Item(
                code="ART-WEIGHT-1246",
                name="Articulo ponderado 1246",
                item_type="goods",
                is_stock_item=True,
                default_uom="UND",
            )
        )
        _stock_entry("ART-WEIGHT-1246", warehouse.code, date(2026, 1, 30), "100")
        _stock_entry("ART-WEIGHT-1246", warehouse.code, date(2026, 1, 31), "-10")
        database.session.commit()

        reporte = get_inventory_turnover(
            OperationalReportFilters(company="cacao", date_from=date(2026, 1, 1), date_to=date(2026, 1, 31))
        )

    fila = next(fila.values for fila in reporte.rows if fila.values["item_code"] == "ART-WEIGHT-1246")
    assert fila["outgoing_qty"] == Decimal("10")
    average_stock = Decimal("190") / Decimal("31")
    assert fila["average_stock_qty"] == average_stock
    assert fila["turnover_ratio"] == Decimal("10") / average_stock
