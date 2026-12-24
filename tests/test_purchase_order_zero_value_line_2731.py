# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2731: la orden de compra representa líneas bonificadas con valor cero."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.compras.services import _save_purchase_order_items
from cacao_accounting.database import Party, PurchaseOrder, PurchaseOrderItem, database

FECHA = date(2026, 5, 15)


def test_descuento_del_cien_por_ciento_conserva_cantidad_y_precio(entorno_contable_aislado):
    """Una línea bonificada queda en cero sin perder cantidad ni tarifa de referencia."""
    app = entorno_contable_aislado.app
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=FECHA,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(order)
    database.session.commit()

    with app.test_request_context(
        "/",
        method="POST",
        data={
            "item_code_0": "ART01",
            "item_name_0": "Articulo bonificado",
            "qty_0": "2",
            "uom_0": "UND",
            "rate_0": "100",
            "discount_percentage_0": "100",
            "item_code_1": "ART01",
            "item_name_1": "Articulo con descuento",
            "qty_1": "1",
            "uom_1": "UND",
            "rate_1": "100",
            "discount_percentage_1": "50",
        },
    ):
        _save_purchase_order_items(order.id)

    items = database.session.execute(select(PurchaseOrderItem).order_by(PurchaseOrderItem.id)).scalars().all()
    assert len(items) == 2
    free_line = next(item for item in items if item.discount_percentage == Decimal("100"))
    assert free_line.qty == Decimal("2.000000000")
    assert free_line.rate == Decimal("100.00000000")
    assert free_line.amount == Decimal("0.00")
    discounted = next(item for item in items if item.discount_percentage == Decimal("50"))
    assert discounted.amount == Decimal("50.00")
