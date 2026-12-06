# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

"""#1456: la conciliacion acepta reference_id del esquema de importacion."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import ARAPLedgerEntry, CompanyParty, Party, PaymentEntry, SalesInvoice, database


def _escenario(app) -> dict:
    """Crea documentos válidos sin materializar partidas en el subledger AR."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        cliente = Party(code=f"REF-{suffix}", name="Cliente ref", is_customer=True, is_active=True)
        database.session.add(cliente)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=cliente.id, is_active=True))
        factura = SalesInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            document_no=f"SI-{suffix}",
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
            payment_type="receive",
            posting_date=date(2026, 5, 15),
            paid_amount=Decimal("100"),
            received_amount=Decimal("100"),
            currency="NIO",
            party_type="customer",
            party_id=cliente.id,
            docstatus=1,
            document_no=f"PE-{suffix}",
        )
        database.session.add_all([factura, pago])
        database.session.commit()
        return {"payment": pago.id, "reference": factura.id, "party": cliente.id}


def test_importador_http_acepta_reference_id_sin_partida_ar_materializada(app, authenticated_client):
    """El API valida reference_id del esquema sin exigir un open item previo."""
    ids = _escenario(app)
    row = {
        "payment_id": ids["payment"],
        "reference_type": "sales_invoice",
        "reference_id": ids["reference"],
        "allocated_amount": "100",
    }
    with app.app_context():
        assert (
            database.session.execute(
                select(ARAPLedgerEntry).where(ARAPLedgerEntry.document_id.in_([ids["payment"], ids["reference"]]))
            )
            .scalars()
            .all()
            == []
        )

    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "payment_reconciliation",
            "context": {
                "company_id": "cacao",
                "allocation_date": date(2026, 5, 15).isoformat(),
                "filters": {"party_type": "customer", "party_id": ids["party"]},
            },
            "rows": [row],
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    payload = response.get_json()
    assert payload["valid"] is True
    assert payload["errors"] == []
    assert payload["rows"] == [
        {
            "payment_id": ids["payment"],
            "reference_type": "sales_invoice",
            "reference_id": ids["reference"],
            "allocated_amount": "100",
        }
    ]
