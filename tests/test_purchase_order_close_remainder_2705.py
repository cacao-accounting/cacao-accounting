# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2705: cierre del remanente de una orden de compra parcialmente recibida."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import (
    DocumentLineFlowState,
    DocumentRelation,
    Party,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _escenario() -> dict[str, str]:
    """OC de 20 unidades con recepción y factura aprobadas por 12."""
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    order = PurchaseOrder(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=FECHA,
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(order)
    database.session.flush()
    order_item = PurchaseOrderItem(
        purchase_order_id=order.id,
        item_code="ART01",
        item_name="Articulo Comercial",
        qty=Decimal("20"),
        qty_in_base_uom=Decimal("20"),
        uom="UND",
        rate=Decimal("50"),
        amount=Decimal("1000"),
        received_qty=Decimal("12"),
        billed_qty=Decimal("12"),
    )
    database.session.add(order_item)
    receipt = PurchaseReceipt(company="cacao", purchase_order_id=order.id, docstatus=1, posting_date=FECHA)
    invoice = PurchaseInvoice(company="cacao", purchase_order_id=order.id, docstatus=1, posting_date=FECHA)
    database.session.add_all([receipt, invoice])
    database.session.flush()
    for target_type, target_id in (("purchase_receipt", receipt.id), ("purchase_invoice", invoice.id)):
        database.session.add(
            DocumentRelation(
                source_type="purchase_order",
                source_id=order.id,
                source_item_id=order_item.id,
                target_type=target_type,
                target_id=target_id,
                target_item_id="",
                company="cacao",
                qty=Decimal("12"),
                qty_in_base_uom=Decimal("12"),
                uom="UND",
                status="active",
                relation_type="fulfillment",
            )
        )
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {
        "order": order.id,
        "order_item": order_item.id,
        "receipt": receipt.id,
        "invoice": invoice.id,
        "admin": admin_id,
    }


def test_cierre_del_remanente_conserva_lo_recibido_y_facturado(entorno_contable_aislado):
    """Se cierran las 8 pendientes sin tocar las 12 ya recibidas y facturadas."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()

    response = _authenticated_client(app, ids["admin"]).post(
        f"/buying/purchase-order/{ids['order']}/close", follow_redirects=True
    )

    assert response.status_code == 200
    assert "Remanente de la Orden de Compra cerrado correctamente." in response.get_data(as_text=True)
    with app.app_context():
        order = database.session.get(PurchaseOrder, ids["order"])
        item = database.session.get(PurchaseOrderItem, ids["order_item"])
        assert order is not None and order.status == "closed"
        assert item is not None
        assert item.qty == Decimal("20.000000000")
        assert item.received_qty == Decimal("12.000000000")
        assert item.billed_qty == Decimal("12.000000000")
        assert database.session.get(PurchaseReceipt, ids["receipt"]).docstatus == 1
        assert database.session.get(PurchaseInvoice, ids["invoice"]).docstatus == 1
        states = (
            database.session.execute(
                select(DocumentLineFlowState).where(
                    DocumentLineFlowState.source_id == ids["order"],
                    DocumentLineFlowState.source_item_id == ids["order_item"],
                )
            )
            .scalars()
            .all()
        )
        assert {(state.target_type, state.closed_qty, state.pending_qty) for state in states} == {
            ("purchase_receipt", Decimal("8.000000000"), Decimal("0.000000000")),
            ("purchase_invoice", Decimal("8.000000000"), Decimal("0.000000000")),
        }

    second = _authenticated_client(app, ids["admin"]).post(f"/buying/purchase-order/{ids['order']}/close")
    assert second.status_code == 400
