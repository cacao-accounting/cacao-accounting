# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1135: el estado de orden compara cantidades en UOM base por línea."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.compras.purchase_reconciliation_service import get_purchase_order_status_report
from cacao_accounting.database import Party, PurchaseOrder, PurchaseOrderItem, database


def test_no_marca_completada_si_otra_linea_sigue_pendiente(entorno_contable):
    """12 UND recibidas de una caja no completan una segunda línea sin recibir."""
    with entorno_contable.app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        suffix = uuid4().hex[:6]
        order = PurchaseOrder(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            document_no=f"PO-1135-{suffix}",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(order)
        database.session.flush()
        database.session.add_all(
            [
                PurchaseOrderItem(
                    purchase_order_id=order.id,
                    item_code="ART01",
                    item_name="Caja",
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("12"),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("12"),
                    received_qty=Decimal("12"),
                    billed_qty=Decimal("0"),
                ),
                PurchaseOrderItem(
                    purchase_order_id=order.id,
                    item_code="ART01",
                    item_name="Unidad pendiente",
                    qty=Decimal("1"),
                    qty_in_base_uom=Decimal("1"),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("10"),
                    received_qty=Decimal("0"),
                    billed_qty=Decimal("0"),
                ),
            ]
        )
        database.session.commit()

        row = next(item for item in get_purchase_order_status_report("cacao") if item["id"] == order.id)

    assert row["ordered_qty"] == Decimal("13")
    assert row["received_qty"] == Decimal("12")
    assert row["receipt_status"] == "Parcial"
    assert row["billing_status"] == "Pendiente"
