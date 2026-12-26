# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2074: la preconciliación valida el tipo de pago."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import CompanyParty, Party, PaymentEntry, PurchaseInvoice, SalesInvoice, database


@pytest.mark.parametrize(
    "party_type,source_type,payment_type",
    [
        ("customer", "sales_invoice", "pay"),
        ("supplier", "purchase_debit_note", "receive"),
    ],
)
def test_api_prevalidacion_rechaza_movimientos_del_mismo_signo(
    app, authenticated_client, party_type, source_type, payment_type
):
    """El API rechaza compensaciones del mismo signo para clientes y proveedores."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        customer = party_type == "customer"
        cliente = Party(
            code=f"TIPO-{suffix}", name="Tercero tipo", is_customer=customer, is_supplier=not customer, is_active=True
        )
        database.session.add(cliente)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=cliente.id, is_active=True))
        model = SalesInvoice if customer else PurchaseInvoice
        party_fields = (
            {"customer_id": cliente.id, "customer_name": cliente.name}
            if customer
            else {
                "supplier_id": cliente.id,
                "supplier_name": cliente.name,
            }
        )
        factura = model(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"TIPO-{suffix}",
            document_type=source_type,
            is_monetary_adjustment=not customer,
            **party_fields,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        pago = PaymentEntry(
            company="cacao",
            payment_type=payment_type,
            posting_date=date(2026, 5, 15),
            paid_amount=Decimal("10") if payment_type == "pay" else Decimal("0"),
            received_amount=Decimal("10") if payment_type == "receive" else Decimal("0"),
            currency="NIO",
            party_type=party_type,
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
                "filters": {"party_type": party_type, "party_id": cliente_id},
            },
            "rows": [
                {
                    "payment_id": pago_id,
                    "reference_type": source_type,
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
