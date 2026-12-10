# SPDX-License-Identifier: Apache-2.0

"""#2567: la edición presenta el precio con la moneda original."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import Party, SalesInvoice, SalesInvoiceItem, database


def test_edicion_hidrata_moneda_y_precio_guardados_en_el_mismo_borrador(app, entorno_contable, authenticated_client):
    """El borrador presenta juntos su moneda y el precio ya persistido."""
    del entorno_contable
    suffix = uuid4().hex[:8]
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=0,
            document_no=f"MONEDA-PRECIO-{suffix}",
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36.5"),
        )
        database.session.add(invoice)
        database.session.flush()
        database.session.add(
            SalesInvoiceItem(
                sales_invoice_id=invoice.id,
                item_code="ART01",
                item_name="Articulo Comercial",
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom="UND",
                rate=Decimal("175.50"),
                amount=Decimal("351.00"),
            )
        )
        database.session.commit()
        invoice_id = invoice.id

    response = authenticated_client().get(f"/sales/sales-invoice/{invoice_id}/edit")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '"currency": "USD"' in html
    assert '"rate": "175.5' in html
