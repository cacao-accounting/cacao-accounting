# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#841: la conciliación conserva qty comercial y cantidad base por separado."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Item,
    ItemUOMConversion,
    StockBin,
    StockEntry,
    StockEntryItem,
    UOM,
    Warehouse,
    database,
)
from cacao_accounting.inventario.services import _save_stock_reconciliation_item


def test_conciliacion_en_caja_guarda_qty_y_base(entorno_contable):
    """1 CAJA se persiste como qty=1 y qty_in_base_uom=12, no como 12 CAJA."""
    app = entorno_contable.app
    with app.app_context():
        suffix = uuid4().hex[:6]
        database.session.add(UOM(code=f"CAJA{suffix[:3]}", name="Caja conciliación", is_active=True))
        database.session.flush()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        database.session.add(
            ItemUOMConversion(
                item_code=item.code,
                from_uom=f"CAJA{suffix[:3]}",
                to_uom=item.default_uom,
                conversion_factor=Decimal("12"),
            )
        )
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
        entry_id = entry.id
        warehouse_code = warehouse.code
        uom_code = f"CAJA{suffix[:3]}"

        with app.test_request_context(
            "/",
            method="POST",
            data={
                "counted_qty_0": "1",
                "uom_0": uom_code,
                "target_valuation_rate_0": "10",
                "target_stock_value_0": "10",
            },
        ):
            locked = database.session.get(StockEntry, entry_id)
            _save_stock_reconciliation_item(locked, 0, item.code, warehouse_code)

        line = locked.items[0] if hasattr(locked, "items") else None
        if line is None:
            from cacao_accounting.database import StockEntryItem

            line = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=entry_id)).scalar_one()

    assert line.qty == Decimal("1")
    assert line.uom == uom_code
    assert line.qty_in_base_uom == Decimal("12")
    assert line.counted_qty == Decimal("12")


def test_sin_counted_qty_no_re_escala_el_default_base(entorno_contable):
    """Si el campo no llega, la cantidad base por defecto no se multiplica por la UOM."""
    app = entorno_contable.app
    with app.app_context():
        suffix = uuid4().hex[:6]
        database.session.add(UOM(code=f"CAJA{suffix[:3]}", name="Caja sin conteo", is_active=True))
        database.session.flush()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(company="cacao")).scalars().first()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        database.session.add(
            ItemUOMConversion(
                item_code=item.code,
                from_uom=f"CAJA{suffix[:3]}",
                to_uom=item.default_uom,
                conversion_factor=Decimal("12"),
            )
        )
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item.code,
                warehouse=warehouse.code,
                actual_qty=Decimal("24"),
                valuation_rate=Decimal("10"),
                stock_value=Decimal("240"),
            )
        )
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
        entry_id = entry.id
        warehouse_code = warehouse.code
        uom_code = f"CAJA{suffix[:3]}"

        with app.test_request_context(
            "/",
            method="POST",
            data={"uom_0": uom_code, "target_valuation_rate_0": "10"},
        ):
            _save_stock_reconciliation_item(entry, 0, item.code, warehouse_code)

        line = database.session.execute(database.select(StockEntryItem).filter_by(stock_entry_id=entry_id)).scalar_one()

    assert line.qty == Decimal("0")
    assert line.qty_in_base_uom == Decimal("0")
    assert line.qty_difference == Decimal("0")
    assert line.counted_qty == Decimal("24")
