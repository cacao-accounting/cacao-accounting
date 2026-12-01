# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1118: el reporte de traslados excluye los sin contabilizar."""

from decimal import Decimal

from cacao_accounting.database import Item, StockEntry, StockEntryItem, UOM, Warehouse, database
from cacao_accounting.reportes.services import OperationalReportFilters, get_inventory_transfers


def _crear_transferencia(item_code: str, warehouse: str, docstatus: int, uom: str) -> StockEntry:
    """Crea una entrada de material_transfer con una línea."""
    database.session.add(Warehouse(code=warehouse, name=f"Bodega {warehouse}", company="cacao"))
    database.session.flush()
    entry = StockEntry(company="cacao", purpose="material_transfer", docstatus=docstatus)
    database.session.add(entry)
    database.session.flush()
    database.session.add(
        StockEntryItem(
            stock_entry_id=entry.id,
            item_code=item_code,
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom=uom,
        )
    )
    database.session.commit()
    return entry


def test_reporte_excluye_transferencias_sin_contabilizar(app):
    """get_inventory_transfers lista solo traslados contabilizados (#1118)."""
    with app.app_context():
        database.session.add(UOM(code="UND1118", name="Unidad 1118"))
        database.session.flush()
        database.session.add(
            Item(code="ART-1118", name="Articulo 1118", item_type="goods", is_stock_item=True, default_uom="UND1118")
        )
        database.session.flush()
        draft = _crear_transferencia("ART-1118", "BOD-1118A", 0, "UND1118")
        posted = _crear_transferencia("ART-1118", "BOD-1118B", 1, "UND1118")
        cancelled = _crear_transferencia("ART-1118", "BOD-1118C", 2, "UND1118")

        report = get_inventory_transfers(OperationalReportFilters(company="cacao"))

        transfer_ids = {row.values["transfer_id"] for row in report.rows}
        assert posted.id in transfer_ids
        assert draft.id not in transfer_ids
        assert cancelled.id not in transfer_ids
        assert report.totals["qty"] == Decimal("10")
        assert report.rows[0].values["status"] == "submitted"


def test_reporte_etiqueta_la_cantidad_base_con_la_uom_base(app):
    """#1038: qty_in_base_uom se presenta con la UOM base, no con la de la línea."""
    with app.app_context():
        database.session.add_all(
            [
                UOM(code="LT1038", name="Litro 1038"),
                UOM(code="CAJA1038", name="Caja 1038"),
            ]
        )
        database.session.flush()
        database.session.add(
            Item(code="ART-1038", name="Artículo 1038", item_type="goods", is_stock_item=True, default_uom="LT1038")
        )
        database.session.add(Warehouse(code="BOD-1038A", name="Bodega 1038 A", company="cacao"))
        database.session.add(Warehouse(code="BOD-1038B", name="Bodega 1038 B", company="cacao"))
        database.session.flush()
        entry = StockEntry(company="cacao", purpose="material_transfer", docstatus=1)
        database.session.add(entry)
        database.session.flush()
        database.session.add(
            StockEntryItem(
                stock_entry_id=entry.id,
                item_code="ART-1038",
                qty=Decimal("1"),
                qty_in_base_uom=Decimal("12"),
                uom="CAJA1038",
                source_warehouse="BOD-1038A",
                target_warehouse="BOD-1038B",
            )
        )
        database.session.commit()

        report = get_inventory_transfers(OperationalReportFilters(company="cacao", item_code="ART-1038"))

        row = report.rows[0].values
        assert row["qty"] == Decimal("12")
        assert row["uom"] == "LT1038"
        assert report.totals["qty"] == Decimal("12")
