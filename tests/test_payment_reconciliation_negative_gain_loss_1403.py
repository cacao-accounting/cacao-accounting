# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1403: el flujo de conciliación rechaza diferencias cambiarias negativas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    Accounts,
    Book,
    DocumentRelation,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    Reconciliation,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount

FECHA = date(2026, 5, 15)


def _escenario(app) -> dict[str, str]:
    """Create a balanced open invoice/payment pair for the cash route."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        ar_account_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="1105")).scalar_one())
        book = database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars().first()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no="SI-1403",
            document_type="sales_invoice",
            customer_id=customer.id,
            customer_name=customer.name,
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        payment = PaymentEntry(
            company="cacao",
            payment_type="receive",
            party_type="customer",
            party_id=customer.id,
            party_name=customer.name,
            posting_date=FECHA,
            paid_amount=Decimal("100"),
            received_amount=Decimal("100"),
            currency="NIO",
            exchange_rate=Decimal("1"),
            docstatus=1,
            document_no="PAY-1403",
        )
        database.session.add_all([invoice, payment])
        database.session.flush()

        openings = [
            ("sales_invoice", str(invoice.id), invoice.document_no, Decimal("100")),
            ("payment_entry", str(payment.id), payment.document_no, Decimal("-100")),
        ]
        for document_type, document_id, document_no, amount in openings:
            ledger = ARAPLedgerEntry(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=customer.id,
                document_type=document_type,
                document_id=document_id,
                document_no=document_no,
                economic_line_id=document_id,
                posting_date=FECHA,
                event_type="opening",
                currency="NIO",
                document_amount=amount,
                voucher_type=document_type,
                voucher_id=document_id,
            )
            database.session.add(ledger)
            database.session.flush()
            accounting_sign = amount
            gl_entry = GLEntry(
                company="cacao",
                ledger_id=book.id,
                account_id=ar_account_id,
                party_type="customer",
                party_id=customer.id,
                posting_date=FECHA,
                voucher_type=document_type,
                voucher_id=document_id,
                debit=max(accounting_sign, Decimal("0")),
                credit=max(-accounting_sign, Decimal("0")),
            )
            database.session.add(gl_entry)
            database.session.flush()
            _add_book_entry(
                ledger,
                book=book,
                amount=amount,
                gl_entry=gl_entry,
            )
            database.session.add(
                ARAPOpenItem(
                    company="cacao",
                    ledger_type="AR",
                    party_type="customer",
                    party_id=customer.id,
                    account_id=ar_account_id,
                    document_type=document_type,
                    document_id=document_id,
                    economic_line_id=document_id,
                    posting_date=FECHA,
                    currency="NIO",
                    original_amount=abs(amount),
                    unallocated_amount=abs(amount),
                    direction="debit" if amount > 0 else "credit",
                    status="open",
                )
            )

        database.session.commit()
        return {"invoice": str(invoice.id), "payment": str(payment.id), "party": str(customer.id)}


def _client(app):
    """Authenticate the seeded administrator for the reconciliation route."""
    client = app.test_client()
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client


def _post(client, ids: dict[str, str], adjustments: dict[str, str]):
    """Submit one ordinary payment allocation with the supplied adjustments."""
    return client.post(
        "/cash_management/payment-reconciliation",
        data={
            "payment_reconciliation_payload": json.dumps(
                {
                    "company": "cacao",
                    "party_type": "customer",
                    "party_id": ids["party"],
                    "allocation_date": FECHA.isoformat(),
                    "lines": [
                        {
                            "payment_id": ids["payment"],
                            "reference_type": "sales_invoice",
                            "reference_id": ids["invoice"],
                            "allocated_amount": "100",
                            **adjustments,
                        }
                    ],
                }
            )
        },
    )


def _snapshot(app, ids: dict[str, str]) -> dict[str, object]:
    """Capture observable balances and persisted reconciliation evidence."""
    with app.app_context():
        invoice = database.session.get(SalesInvoice, ids["invoice"])
        payment = database.session.get(PaymentEntry, ids["payment"])
        references = database.session.execute(
            select(PaymentReference).filter_by(payment_id=ids["payment"]).order_by(PaymentReference.id)
        ).scalars()
        relations = database.session.execute(
            select(DocumentRelation)
            .where(
                DocumentRelation.source_id == ids["invoice"],
                DocumentRelation.target_id == ids["payment"],
            )
            .order_by(DocumentRelation.id)
        ).scalars()
        reconciliations = database.session.execute(
            select(Reconciliation).filter_by(company="cacao", party_id=ids["party"]).order_by(Reconciliation.id)
        ).scalars()
        ledger_entries = database.session.execute(
            select(ARAPLedgerEntry)
            .where(ARAPLedgerEntry.document_id.in_([ids["invoice"], ids["payment"]]))
            .order_by(ARAPLedgerEntry.id)
        ).scalars()
        return {
            "invoice_outstanding": invoice.outstanding_amount,
            "payment_unallocated": compute_payment_unallocated_amount(payment),
            "references": [(row.id, row.allocated_amount, row.gain_loss_amount, row.difference_amount) for row in references],
            "relations": [(row.id, row.source_type, row.source_id, row.target_type, row.target_id) for row in relations],
            "reconciliations": [(row.id, row.recon_type, row.recon_date) for row in reconciliations],
            "ledger": [(row.id, row.document_id, row.event_type, row.document_amount) for row in ledger_entries],
        }


@pytest.mark.parametrize(
    "adjustments",
    [
        {"gain_loss_amount": "-10"},
        {"gain_loss_amount": "0", "difference_amount": "-1"},
    ],
    ids=["negative-gain-loss", "negative-difference"],
)
def test_route_rechaza_diferencias_negativas_sin_dejar_aplicacion_parcial(entorno_contable_aislado, adjustments):
    """#1403: las entradas negativas fallan y el request revierte la reconciliación."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario(app)
    client = _client(app)
    before = _snapshot(app, ids)

    response = _post(client, ids, adjustments)

    assert response.status_code == 409
    assert "diferencia de cambio no puede ser negativa" in response.get_data(as_text=True)
    assert _snapshot(app, ids) == before


def test_route_permite_conciliar_despues_de_rechazar_diferencia_negativa(entorno_contable_aislado):
    """#1403: corregir la diferencia permite aplicar el pago completo tras el rechazo."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario(app)
    client = _client(app)

    rechazo = _post(client, ids, {"gain_loss_amount": "-10"})

    assert rechazo.status_code == 409
    assert _snapshot(app, ids)["reconciliations"] == []

    aplicacion = _post(client, ids, {})

    assert aplicacion.status_code == 302
    after = _snapshot(app, ids)
    assert after["invoice_outstanding"] == Decimal("0")
    assert after["payment_unallocated"] == Decimal("0")
    assert [(row[1], row[2], row[3]) for row in after["references"]] == [(Decimal("100"), Decimal("0"), Decimal("0"))]
    assert len(after["relations"]) == 1
    assert [(row[1], row[2]) for row in after["reconciliations"]] == [("AR", FECHA)]
