# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1215: la conciliación conserva lote y serial para artículos controlados."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import Batch, Item, StockEntry, StockEntryItem, Warehouse, database
from cacao_accounting.inventario.service import validate_stock_reconciliation_line_keys
from cacao_accounting.inventario.services import _save_stock_reconciliation_item


def test_conciliacion_persiste_lote_y_serial(entorno_contable):
    """La línea guarda batch_id y serial_no enviados desde el formulario."""
    app = entorno_contable.app
    with app.app_context():
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        batch = Batch(item_code=item.code, batch_no=f"LOTE-{uuid4().hex[:6]}", is_active=True)
        database.session.add(batch)
        database.session.flush()
        entry = StockEntry(
            company="cacao",
            purpose="stock_reconciliation",
            docstatus=0,
            from_warehouse=warehouse.code,
            to_warehouse=warehouse.code,
        )
        database.session.add(entry)
        database.session.flush()
        database.session.commit()

        serial_no = f"SER-{uuid4().hex[:6]}"
        with app.test_request_context(
            "/",
            method="POST",
            data={
                "counted_qty_0": "1",
                "uom_0": item.default_uom,
                "target_valuation_rate_0": "10",
                "batch_id_0": batch.id,
                "serial_no_0": serial_no,
            },
        ):
            _save_stock_reconciliation_item(entry, 0, item.code, warehouse.code)
            line = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=entry.id)).scalar_one()

    assert line.batch_id == batch.id
    assert line.serial_no.startswith("SER-")


def test_duplicado_permite_mismo_item_y_bodega_con_serial_distinto():
    """Dos seriales del mismo artículo y bodega son líneas válidas distintas."""
    validate_stock_reconciliation_line_keys("cacao", [("ART01", "BOD01", "SER-A"), ("ART01", "BOD01", "SER-B")])


def test_duplicado_sigue_rechazando_misma_dimension():
    """El mismo item, bodega y serial no puede repetirse."""
    import pytest

    from cacao_accounting.inventario.service import InventoryServiceError

    with pytest.raises(InventoryServiceError):
        validate_stock_reconciliation_line_keys("cacao", [("ART01", "BOD01", "SER-A"), ("ART01", "BOD01", "SER-A")])
