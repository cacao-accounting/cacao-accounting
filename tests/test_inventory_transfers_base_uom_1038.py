# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1038: el reporte de traslados etiqueta la cantidad con la UOM base."""

from __future__ import annotations

from decimal import Decimal

from cacao_accounting.database import Item, ItemUOMConversion, StockEntry, StockEntryItem, UOM, Warehouse, database
from cacao_accounting.reportes.services import OperationalReportFilters, get_inventory_transfers


def test_traslado_en_caja_reporta_cantidad_y_uom_base(entorno_contable_aislado):
    """Una transferencia de 1 CAJA (12 UND) se muestra como 12 UND, no 12 CAJA."""
    app = entorno_contable_aislado.app
    with app.app_context():
        database.session.add_all(
            [
                UOM(code="CAJA1038", name="Caja 1038", is_active=True),
                UOM(code="UND1038", name="Unidad 1038", is_active=True),
            ]
        )
        database.session.flush()
        database.session.add(
            Item(
                code="ART-1038",
                name="Articulo 1038",
                item_type="goods",
                is_stock_item=True,
                default_uom="UND1038",
            )
        )
        database.session.add(
            ItemUOMConversion(
                item_code="ART-1038",
                from_uom="CAJA1038",
                to_uom="UND1038",
                conversion_factor=Decimal("12"),
            )
        )
        database.session.add(Warehouse(code="BOD-1038", name="Bodega 1038", company="cacao"))
        database.session.flush()
        entry = StockEntry(company="cacao", purpose="material_transfer", docstatus=1)
        database.session.add(entry)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=entry.id,
                item_code="ART-1038",
                qty=Decimal("1"),
                # 1 CAJA × 12 UND/CAJA = 12 UND, almacenadas en UOM base.
                qty_in_base_uom=Decimal("12"),
                uom="CAJA1038",
            )
        )
        database.session.commit()

        report = get_inventory_transfers(OperationalReportFilters(company="cacao"))

    row = next(row for row in report.rows if row.values["transfer_id"] == entry.id)
    assert row.values["qty"] == Decimal("12")
    assert row.values["uom"] == "UND1038"
    assert report.totals["qty"] == Decimal("12")
