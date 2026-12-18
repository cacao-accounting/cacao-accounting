# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Purchase reconciliation displays transaction currency at each amount."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Currency,
    Item,
    Party,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseReceipt,
    PurchaseReceiptItem,
    PurchaseReconciliation,
    UOM,
    Warehouse,
    database,
)


def test_purchase_reconciliation_labels_order_invoice_receipt_and_panel_amounts(app, entorno_contable, authenticated_client):
    """Equal nominal totals remain distinguishable in the reconciliation UI."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
        item = database.session.execute(database.select(Item).filter_by(code="ART01")).scalar_one()
        uom = database.session.execute(database.select(UOM).filter_by(code="UND")).scalar_one()
        warehouse = database.session.execute(database.select(Warehouse).filter_by(code="BOD01")).scalar_one()
        eur = database.session.execute(database.select(Currency).filter_by(code="EUR")).scalar_one_or_none()
        if eur is None:
            database.session.add(Currency(code="EUR", name="Euro", decimals=2, active=True, default=False))
            database.session.flush()
        order = PurchaseOrder(
            company="cacao",
            document_no=f"PO-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="EUR",
            grand_total=Decimal("100"),
        )
        invoice = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"PI-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="USD",
            grand_total=Decimal("100"),
        )
        invoice_two_way = PurchaseInvoice(
            company="cacao",
            document_type="purchase_invoice",
            document_no=f"PI-2W-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="USD",
            grand_total=Decimal("80"),
        )
        receipt = PurchaseReceipt(
            company="cacao",
            document_no=f"PR-{suffix}",
            supplier_id=supplier.id,
            supplier_name=supplier.name,
            purchase_order_id=order.id,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            transaction_currency="EUR",
            grand_total=Decimal("100"),
        )
        database.session.add_all([order, invoice, invoice_two_way, receipt])
        database.session.flush()
        database.session.add(
            PurchaseReceiptItem(
                purchase_receipt_id=receipt.id,
                item_code=item.code,
                item_name=item.name,
                qty=Decimal("2"),
                qty_in_base_uom=Decimal("2"),
                uom=uom.code,
                rate=Decimal("50"),
                amount=Decimal("100"),
                warehouse=warehouse.code,
            )
        )
        database.session.add(
            PurchaseReconciliation(
                company="cacao",
                purchase_order_id=order.id,
                purchase_receipt_id=receipt.id,
                purchase_invoice_id=invoice.id,
                matched_amount=Decimal("25"),
                status="partial",
                matching_type="3-way",
            )
        )
        database.session.add(
            PurchaseReconciliation(
                company="cacao",
                purchase_order_id=order.id,
                purchase_invoice_id=invoice_two_way.id,
                matched_amount=Decimal("15"),
                status="partial",
                matching_type="2-way",
            )
        )
        database.session.commit()
        document_ids = {
            "order": order.id,
            "receipt": receipt.id,
            "invoice": invoice.id,
            "invoice_two_way": invoice_two_way.id,
        }
        document_numbers = {
            "order": order.document_no,
            "receipt": receipt.document_no,
            "invoice": invoice.document_no,
            "invoice_two_way": invoice_two_way.document_no,
        }

    client = authenticated_client("admin")
    report = client.get("/buying/purchase-reconciliation?company=cacao")

    assert report.status_code == 200
    report_html = report.get_data(as_text=True)
    assert "EUR 100.00" in report_html
    assert "USD 100.00" in report_html
    assert "EUR 100.00" in report_html

    panel = client.get("/buying/purchase-reconciliation/panel?company=cacao")

    assert panel.status_code == 200
    panel_html = panel.get_data(as_text=True)
    assert "USD 25.00" in panel_html
    assert document_numbers["order"] in panel_html
    assert document_numbers["receipt"] in panel_html
    assert document_numbers["invoice"] in panel_html
    assert document_numbers["invoice_two_way"] in panel_html
    assert f'href="/buying/purchase-receipt/{document_ids["receipt"]}"' in panel_html
    assert f'href="/buying/purchase-invoice/{document_ids["invoice"]}"' in panel_html
    assert f'href="/buying/purchase-invoice/{document_ids["invoice_two_way"]}"' in panel_html
