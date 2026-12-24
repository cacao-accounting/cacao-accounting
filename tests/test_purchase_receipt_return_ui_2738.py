# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2738: la devolución de recepción conserva cantidades y moneda."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import Party, PurchaseReceipt, PurchaseReceiptItem, User, database

FECHA = date(2026, 5, 15)


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _receipt() -> str:
    """Recepción aprobada con dos líneas para devolver."""
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    receipt = PurchaseReceipt(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        posting_date=FECHA,
        docstatus=1,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(receipt)
    database.session.flush()
    database.session.add_all(
        [
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal("10"),
                qty_in_base_uom=Decimal("10"),
                uom="UND",
                rate=Decimal("30"),
                amount=Decimal("300"),
                warehouse="BOD01",
            ),
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="UND",
                rate=Decimal("40"),
                amount=Decimal("200"),
                warehouse="BOD01",
            ),
        ]
    )
    database.session.commit()
    return str(receipt.id)


def test_devolucion_precarga_moneda_y_permite_cantidad_cero(entorno_contable_aislado):
    """El formulario de devolución envía la moneda heredada y admite excluir una línea."""
    app = entorno_contable_aislado.app
    with app.app_context():
        receipt_id = _receipt()
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

    client = _authenticated_client(app, admin_id)
    response = client.get(f"/buying/purchase-receipt/new?from_receipt={receipt_id}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '"currency": "NIO"' in html
    assert '"transaction_currency": "NIO"' in html
    assert '"to_warehouse": "BOD01"' in html
    assert "initialValue: header.to_warehouse" in html
    assert '"allowZeroQty": true' in html
    assert ':min="allowZeroQty ? 0 : 0.0001"' in html
    assert 'x-show="!header.currency"' not in html

    normal = client.get("/buying/purchase-receipt/new").get_data(as_text=True)
    assert '"allowZeroQty": false' in normal

    with app.app_context():
        draft = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            is_return=True,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(draft)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=draft.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="UND",
                rate=Decimal("40"),
                amount=Decimal("200"),
                warehouse="BOD01",
            )
        )
        database.session.commit()
        draft_id = str(draft.id)

    edit_html = client.get(f"/buying/purchase-receipt/{draft_id}/edit").get_data(as_text=True)
    assert '"allowZeroQty": true' in edit_html
    assert '"currency": "NIO"' in edit_html
    assert '"to_warehouse": "BOD01"' in edit_html
    assert "initialValue: header.to_warehouse" in edit_html


def test_hidrata_moneda_funcional_si_el_documento_no_la_tiene(entorno_contable_aislado):
    """Ni la edición ni la devolución derivada quedan bloqueadas por moneda vacía."""
    app = entorno_contable_aislado.app
    with app.app_context():
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        receipt = PurchaseReceipt(
            company="cacao",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=FECHA,
            docstatus=1,
            transaction_currency=None,
            base_currency=None,
            exchange_rate=None,
        )
        database.session.add(receipt)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="UND",
                rate=Decimal("40"),
                amount=Decimal("200"),
            )
        )
        draft = PurchaseReceipt(
            company="cacao",
            posting_date=FECHA,
            docstatus=0,
            is_return=True,
            transaction_currency=None,
            base_currency=None,
            exchange_rate=None,
        )
        database.session.add(draft)
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=draft.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal("5"),
                qty_in_base_uom=Decimal("5"),
                uom="UND",
                rate=Decimal("40"),
                amount=Decimal("200"),
            )
        )
        database.session.commit()
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        receipt_id, draft_id = str(receipt.id), str(draft.id)

    client = _authenticated_client(app, admin_id)
    edit_html = client.get(f"/buying/purchase-receipt/{draft_id}/edit").get_data(as_text=True)
    assert '"currency": "NIO"' in edit_html
    return_html = client.get(f"/buying/purchase-receipt/new?from_receipt={receipt_id}").get_data(as_text=True)
    assert '"currency": "NIO"' in return_html
