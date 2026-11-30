# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1858: la reversa restaura cada capa FIFO consumida por la salida."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.contabilidad.posting_service import _create_stock_reversal
from cacao_accounting.database import (
    Item,
    StockBin,
    StockLedgerEntry,
    StockValuationLayer,
    UOM,
    Warehouse,
    database,
)

FECHA = date(2026, 5, 15)


def test_reversa_de_salida_multicapa_restaura_las_capas_originales(entorno_contable_aislado):
    """Una salida que consumió 2 capas devuelve 2 capas positivas con su origen."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    item_code = f"ART-1858-{suffix}"
    warehouse = f"WH-1858-{suffix}"
    uom = f"U-1858-{suffix}"
    with app.app_context():
        database.session.add(UOM(code=uom, name="Unidad 1858", is_active=True))
        database.session.flush()
        database.session.add_all(
            [
                Item(code=item_code, name="Artículo 1858", item_type="goods", is_stock_item=True, default_uom=uom),
                Warehouse(code=warehouse, name="Bodega 1858", company="cacao"),
            ]
        )
        database.session.flush()
        database.session.add(
            StockBin(
                company="cacao",
                item_code=item_code,
                warehouse=warehouse,
                actual_qty=Decimal("0"),
                stock_value=Decimal("0"),
                valuation_rate=Decimal("0"),
            )
        )
        movement = StockLedgerEntry(
            posting_date=FECHA,
            company="cacao",
            item_code=item_code,
            warehouse=warehouse,
            qty_change=Decimal("-5"),
            qty_after_transaction=Decimal("0"),
            valuation_rate=Decimal("12"),
            stock_value_difference=Decimal("-60"),
            stock_value=Decimal("0"),
            voucher_type="delivery_note",
            voucher_id=f"DN-{suffix}",
        )
        database.session.add(movement)
        database.session.flush()
        database.session.add(
            StockValuationLayer(
                company="cacao",
                item_code=item_code,
                warehouse=warehouse,
                posting_date=FECHA,
                qty=Decimal("-5"),
                rate=Decimal("12"),
                stock_value_difference=Decimal("-60"),
                remaining_qty=Decimal("0"),
                remaining_stock_value=Decimal("0"),
                voucher_type="delivery_note",
                voucher_id=f"DN-{suffix}",
                consumed_layers=json.dumps(
                    [
                        {"layer_id": "LAYER-A", "qty": "2", "rate": "10"},
                        {"layer_id": "LAYER-B", "qty": "3", "rate": "13.33333333"},
                    ]
                ),
            )
        )
        database.session.commit()

        _create_stock_reversal(None, movement, FECHA)
        database.session.commit()

        restored = (
            database.session.execute(
                database.select(StockValuationLayer)
                .where(StockValuationLayer.voucher_id == f"DN-{suffix}", StockValuationLayer.qty > 0)
                .order_by(StockValuationLayer.source_layer_id)
            )
            .scalars()
            .all()
        )

    assert [layer.source_layer_id for layer in restored] == ["LAYER-A", "LAYER-B"]
    assert [layer.qty for layer in restored] == [Decimal("2"), Decimal("3")]
    assert sum((layer.stock_value_difference for layer in restored), Decimal("0")) == Decimal("60")
