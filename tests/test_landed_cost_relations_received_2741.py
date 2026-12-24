# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2741: las relaciones OC→ILC conservan solo lo efectivamente recibido."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.compras.services import _close_unreceived_landed_cost_relations
from cacao_accounting.database import (
    DocumentRelation,
    ImportLandedCost,
    ImportLandedCostItem,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    UOM,
    database,
)
from cacao_accounting.document_flow.repository import get_line_flow_state

FECHA = date(2026, 5, 15)


def test_linea_no_recibida_libera_su_remanente(entorno_contable_aislado):
    """A y B recibidas conservan su relación; C se revierte para otro embarque."""
    del entorno_contable_aislado
    uom = database.session.execute(select(UOM.code)).scalars().first()
    order = PurchaseOrder(company="cacao", posting_date=FECHA, docstatus=1, transaction_currency="NIO")
    database.session.add(order)
    database.session.flush()
    landed = ImportLandedCost(
        company="cacao", posting_date=FECHA, purchase_order_id=order.id, docstatus=1, allocation_method="by_value"
    )
    database.session.add(landed)
    database.session.flush()
    landed_items = []
    for qty in (6, 4, 5):
        item = ImportLandedCostItem(
            import_landed_cost_id=landed.id,
            item_code="ART01",
            item_name="Articulo",
            qty=Decimal(qty),
            uom=uom,
            rate=Decimal("10"),
            amount=Decimal(qty * 10),
        )
        database.session.add(item)
        landed_items.append(item)
    order_items = []
    for qty in (6, 4, 5):
        item = PurchaseOrderItem(
            purchase_order_id=order.id,
            item_code="ART01",
            item_name="Articulo",
            qty=Decimal(qty),
            qty_in_base_uom=Decimal(qty),
            uom=uom,
            rate=Decimal("10"),
            amount=Decimal(qty * 10),
        )
        database.session.add(item)
        order_items.append(item)
    database.session.flush()
    for item, order_item in zip(landed_items, order_items):
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=order.id,
                source_item_id=order_item.id,
                target_type="import_landed_cost",
                target_id=landed.id,
                target_item_id=item.id,
                company="cacao",
                qty=item.qty,
                qty_in_base_uom=item.qty,
                uom=uom,
                amount=item.amount,
                relation_type="shipment",
                status="active",
            )
        )
    receipt = PurchaseReceipt(company="cacao", posting_date=FECHA, docstatus=0, transaction_currency="NIO")
    database.session.add(receipt)
    database.session.flush()
    for item, qty in zip(landed_items[:2], (Decimal("6"), Decimal("4"))):
        receipt_item = PurchaseReceiptItem(
            purchase_receipt_id=receipt.id, item_code="ART01", qty=qty, uom=uom, rate=Decimal("10"), amount=qty * 10
        )
        database.session.add(receipt_item)
        database.session.flush()
        database.session.add(
            DocumentRelation(
                source_type="import_landed_cost",
                source_id=landed.id,
                source_item_id=item.id,
                target_type="purchase_receipt",
                target_id=receipt.id,
                target_item_id=receipt_item.id,
                company="cacao",
                qty=qty,
                qty_in_base_uom=qty,
                uom=uom,
                relation_type="shipment",
                status="active",
            )
        )
    database.session.commit()

    _close_unreceived_landed_cost_relations(receipt, landed)
    database.session.commit()

    statuses = {
        relation.target_item_id: relation.status
        for relation in database.session.execute(
            select(DocumentRelation).where(
                DocumentRelation.source_type == "purchase_order",
                DocumentRelation.target_id == landed.id,
            )
        )
        .scalars()
        .all()
    }
    assert statuses == {landed_items[0].id: "active", landed_items[1].id: "active", landed_items[2].id: "reverted"}
    state = get_line_flow_state("purchase_order", order.id, order_items[2].id, "import_landed_cost")
    assert state is not None
    assert state.processed_qty == Decimal("0")
    assert state.pending_qty == Decimal("5.000000000")
    assert state.line_status == "open"
