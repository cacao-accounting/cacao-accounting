# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1333: duplicar una orden no puede sobreconsumir su solicitud."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from cacao_accounting.compras.services import _validate_purchase_order_source_capacity
from cacao_accounting.database import (
    DocumentRelation,
    Party,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseRequest,
    PurchaseRequestItem,
    database,
)


def _order(number: str, supplier_id: str, supplier_name: str) -> PurchaseOrder:
    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier_id,
        supplier_name=supplier_name,
        document_no=number,
        posting_date=date(2026, 5, 15),
        docstatus=0,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(order)
    database.session.flush()
    return order


def test_orden_duplicada_no_puede_aprobar_sobre_solicitud_agotada(entorno_contable):
    """Una solicitud de 10 ya consumida por 10 no acepta otra orden de 10."""
    with entorno_contable.app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        request = PurchaseRequest(
            company="cacao",
            document_no="PR-1333",
            posting_date=date(2026, 5, 15),
            docstatus=1,
        )
        database.session.add(request)
        database.session.flush()
        request_item = PurchaseRequestItem(
            purchase_request_id=request.id,
            item_code="ART01",
            item_name="Artículo 1333",
            qty=Decimal("10"),
            qty_in_base_uom=Decimal("10"),
            uom="UND",
            rate=Decimal("10"),
            amount=Decimal("100"),
        )
        database.session.add(request_item)
        database.session.flush()
        first = _order("PO-1333-A", supplier.id, supplier.name)
        duplicate = _order("PO-1333-B", supplier.id, supplier.name)
        for order in (first, duplicate):
            item = PurchaseOrderItem(
                purchase_order_id=order.id,
                item_code="ART01",
                item_name="Artículo 1333",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("10"),
                amount=Decimal("100"),
            )
            database.session.add(item)
            database.session.flush()
            database.session.add(
                DocumentRelation(
                    company="cacao",
                    source_type="purchase_request",
                    source_id=request.id,
                    source_item_id=request_item.id,
                    target_type="purchase_order",
                    target_id=order.id,
                    target_item_id=item.id,
                    qty=Decimal("10"),
                    qty_in_base_uom=Decimal("10"),
                    uom="UND",
                    rate=Decimal("10"),
                    amount=Decimal("100"),
                    relation_type="order",
                    revision=1,
                    status="active",
                )
            )
        first.docstatus = 1
        database.session.commit()

        with pytest.raises(ValueError, match="excede la capacidad"):
            _validate_purchase_order_source_capacity(duplicate.id)
