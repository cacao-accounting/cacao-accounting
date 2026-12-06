# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2073: la conciliación valida el subtipo real del documento."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    CompanyParty,
    DocumentRelation,
    Party,
    PaymentEntry,
    PaymentReference,
    Reconciliation,
    SalesInvoice,
    database,
)
from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount

FECHA = date(2026, 5, 15)
RUTA_CONCILIACION = "/cash_management/payment-reconciliation"


def _escenario(app) -> tuple[str, str, str]:
    """Crea una factura y un pago aprobados de un mismo cliente y compañía."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        cliente = Party(code=f"SUB-{suffix}", name="Cliente subtipo", is_customer=True, is_active=True)
        database.session.add(cliente)
        database.session.flush()
        database.session.add(CompanyParty(company="cacao", party_id=cliente.id, is_active=True))
        factura = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"SUB-{suffix}",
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
            posting_date=FECHA,
            received_amount=Decimal("100"),
            paid_amount=Decimal("100"),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            party_type="customer",
            party_id=cliente.id,
            docstatus=1,
            document_no=f"PAY-SUB-{suffix}",
        )
        database.session.add_all([factura, pago])
        database.session.flush()
        database.session.add_all(
            [
                ARAPLedgerEntry(
                    company="cacao",
                    ledger_type="AR",
                    party_type="customer",
                    party_id=cliente.id,
                    document_type="sales_invoice",
                    document_id=factura.id,
                    document_no=factura.document_no,
                    posting_date=FECHA,
                    event_type="opening",
                    currency="NIO",
                    document_amount=Decimal("100"),
                ),
                ARAPLedgerEntry(
                    company="cacao",
                    ledger_type="AR",
                    party_type="customer",
                    party_id=cliente.id,
                    document_type="payment_entry",
                    document_id=pago.id,
                    document_no=pago.document_no,
                    posting_date=FECHA,
                    event_type="opening",
                    currency="NIO",
                    document_amount=Decimal("-100"),
                ),
            ]
        )
        database.session.commit()
        return str(factura.id), str(pago.id), str(cliente.id)


def _payload(factura_id: str, pago_id: str, cliente_id: str) -> dict:
    """Construye la fila que clasifica erróneamente la factura como nota débito."""
    return {
        "company": "cacao",
        "party_type": "customer",
        "party_id": cliente_id,
        "allocation_date": FECHA.isoformat(),
        "lines": [
            {
                "payment_id": pago_id,
                "reference_type": "sales_debit_note",
                "reference_id": factura_id,
                "allocated_amount": "100",
            }
        ],
    }


def test_prevalidacion_http_rechaza_alias_de_nota_sobre_factura(app, authenticated_client):
    """El API devuelve error de tipo cuando una factura llega como nota débito."""
    factura_id, pago_id, cliente_id = _escenario(app)
    response = authenticated_client("admin").post(
        "/api/line-import/validate",
        json={
            "doctype": "payment_reconciliation",
            "context": {
                "company_id": "cacao",
                "allocation_date": FECHA.isoformat(),
                "filters": {"party_type": "customer", "party_id": cliente_id},
            },
            "rows": [
                {
                    "payment_id": pago_id,
                    "reference_type": "sales_debit_note",
                    "reference_id": factura_id,
                    "allocated_amount": "100",
                }
            ],
        },
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    result = response.get_json()
    assert result["valid"] is False
    assert result["rows"] == []
    assert any(
        error["field"] == "reference_type" and error["message"] == "El subtipo del documento no coincide con la referencia."
        for error in result["errors"]
    )


def test_post_rechaza_alias_de_nota_sin_efectos_parciales(app, authenticated_client):
    """El POST final rechaza el alias sin guardar conciliación ni aplicación."""
    factura_id, pago_id, cliente_id = _escenario(app)
    response = authenticated_client("admin").post(
        RUTA_CONCILIACION,
        data={"payment_reconciliation_payload": json.dumps(_payload(factura_id, pago_id, cliente_id))},
    )

    assert response.status_code == 409
    assert "El subtipo del documento no coincide con la referencia." in response.get_data(as_text=True)
    with app.app_context():
        assert (
            database.session.execute(select(Reconciliation).filter_by(party_id=cliente_id, recon_date=FECHA)).scalars().all()
            == []
        )
        assert database.session.execute(select(PaymentReference).filter_by(payment_id=pago_id)).scalars().all() == []
        assert database.session.execute(select(DocumentRelation).filter_by(target_id=pago_id)).scalars().all() == []
        movimientos = (
            database.session.execute(
                select(ARAPLedgerEntry)
                .where(ARAPLedgerEntry.document_id.in_([factura_id, pago_id]))
                .order_by(ARAPLedgerEntry.document_id)
            )
            .scalars()
            .all()
        )
        assert len(movimientos) == 2
        assert {row.document_id: (row.event_type, row.document_amount) for row in movimientos} == {
            factura_id: ("opening", Decimal("100")),
            pago_id: ("opening", Decimal("-100")),
        }
        factura = database.session.get(SalesInvoice, factura_id)
        pago = database.session.get(PaymentEntry, pago_id)
        assert factura is not None and factura.outstanding_amount == Decimal("100")
        assert pago is not None and compute_payment_unallocated_amount(pago) == Decimal("100")
