# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2533: la ficha de factura enlaza fuentes con sus códigos legibles."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

from cacao_accounting.database import Party, PurchaseInvoice, PurchaseOrder, PurchaseReceipt, User, database


def test_factura_muestra_enlaces_legibles_a_orden_y_recepcion(entorno_contable_aislado):
    """Las referencias de compra usan el número documental y llevan a su fuente."""
    app = entorno_contable_aislado.app
    suffix = uuid4().hex[:8].upper()
    with app.app_context():
        supplier = database.session.execute(database.select(Party).where(Party.is_supplier.is_(True))).scalars().first()
        assert supplier is not None
        order = PurchaseOrder(
            company="cacao",
            document_no=f"OC-LEGIBLE-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 12, 1),
            docstatus=1,
        )
        receipt = PurchaseReceipt(
            company="cacao",
            document_no=f"REC-LEGIBLE-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_order_id=order.id,
            posting_date=date(2026, 12, 2),
            docstatus=1,
        )
        database.session.add_all([order, receipt])
        database.session.flush()
        invoice = PurchaseInvoice(
            company="cacao",
            document_no=f"FC-LEGIBLE-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_order_id=order.id,
            purchase_receipt_id=receipt.id,
            posting_date=date(2026, 12, 3),
            docstatus=0,
            document_type="purchase_invoice",
        )
        database.session.add(invoice)
        database.session.commit()
        invoice_id, order_id, receipt_id = invoice.id, order.id, receipt.id
        admin_user = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        user_id, auth_version = admin_user.id, admin_user.auth_version

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True

    response = client.get(f"/buying/purchase-invoice/{invoice_id}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'<a href="/buying/purchase-order/{order_id}">OC-LEGIBLE-{suffix}</a>' in html
    assert f'<a href="/buying/purchase-receipt/{receipt_id}">REC-LEGIBLE-{suffix}</a>' in html
