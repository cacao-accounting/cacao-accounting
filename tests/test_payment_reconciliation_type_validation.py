# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2074: la preconciliación valida el tipo de pago."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import CompanyParty, Party, PaymentEntry, SalesInvoice, database


def test_api_prevalidacion_rechaza_pago_pay_contra_factura_venta(app, authenticated_client):
    """El API rechaza un pago de salida contra una factura por cobrar."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        cliente = Party(code=f"TIPO-{suffix}", name="Cliente tipo", is_customer=True, is_active=True)
        database.session.add(cliente)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=cliente.id, is_active=True))
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"TIPO-{suffix}",
            document_type="sales_invoice",
            customer_id=cliente.id,
            customer_name=cliente.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        pago = PaymentEntry(
            company="cacao",
            payment_type="pay",
            posting_date=date(2026, 5, 15),
            paid_amount=Decimal("10"),
            received_amount=Decimal("0"),
            currency="NIO",
            party_type="customer",
            party_id=cliente.id,
            docstatus=1,
            document_no=f"PAY-{suffix}",
        )
        database.session.add_all([factura, pago])
        database.session.commit()
        factura_id, pago_id, cliente_id = factura.id, pago.id, cliente.id

    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "payment_reconciliation",
            "context": {
                "company_id": "cacao",
                "allocation_date": "2026-05-15",
                "filters": {"party_type": "customer", "party_id": cliente_id},
            },
            "rows": [
                {
                    "payment_id": pago_id,
                    "reference_type": "sales_invoice",
                    "reference_id": factura_id,
                    "allocated_amount": "10",
                }
            ],
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    result = response.get_json()
    assert result["valid"] is False
    assert result["rows"] == []
    assert any(
        error["field"] == "payment_id" and error["message"] == "El tipo de pago no coincide con el documento de referencia."
        for error in result["errors"]
    )
