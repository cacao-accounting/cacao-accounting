# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""El reporte excluye traslados no contabilizados y de otras compañías."""

from decimal import Decimal

from cacao_accounting.database import Entity, Item, StockEntry, StockEntryItem, UOM, Warehouse, database
from cacao_accounting.reportes.services import OperationalReportFilters, get_inventory_transfers


def _crear_transferencia(item_code: str, warehouse: str, docstatus: int, uom: str, *, company: str = "cacao") -> StockEntry:
    """Crea una entrada de material_transfer con una línea."""
    database.session.add(Warehouse(code=warehouse, name=f"Bodega {warehouse}", company=company))
    database.session.flush()
    entry = StockEntry(company=company, purpose="material_transfer", docstatus=docstatus)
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


def test_reporte_acota_compania_y_excluye_transferencias_sin_contabilizar(app):
    """El reporte incluye solo traslados contabilizados de la compañía pedida."""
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
        beta = Entity(
            code="beta1118",
            name="Beta 1118",
            company_name="Compañía Beta 1118",
            tax_id="TAX-BETA-1118",
            currency="NIO",
            enabled=True,
        )
        database.session.add(beta)
        database.session.commit()
        other_company = _crear_transferencia("ART-1118", "BOD-1118D", 1, "UND1118", company=beta.code)

        report = get_inventory_transfers(OperationalReportFilters(company="cacao", item_code="ART-1118"))

        transfer_ids = {row.values["transfer_id"] for row in report.rows}
        assert transfer_ids == {posted.id}
        assert draft.id not in transfer_ids
        assert cancelled.id not in transfer_ids
        assert other_company.id not in transfer_ids
        assert report.totals["qty"] == Decimal("10")
        assert report.rows[0].values["status"] == "submitted"
