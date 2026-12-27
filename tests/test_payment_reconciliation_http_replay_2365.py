# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2365: el replay HTTP de una conciliación AR/AP aplicada devuelve 409."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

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
    PurchaseInvoice,
    Reconciliation,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.document_flow.payment import compute_payment_unallocated_amount

FECHA = date(2026, 5, 15)
PATH = "/cash_management/payment-reconciliation"


def _escenario(party_type: str) -> tuple[str, str, str]:
    """Crea factura y pago AP/AR con apertura real del subledger."""
    codigo = "CLI001" if party_type == "customer" else "PRV001"
    party_id = str(database.session.execute(select(Party.id).filter_by(code=codigo)).scalar_one())
    payment_type = "receive" if party_type == "customer" else "pay"
    ledger_type = "AR" if party_type == "customer" else "AP"
    comunes = {
        "company": "cacao",
        "posting_date": FECHA,
        "docstatus": 1,
        "transaction_currency": "NIO",
        "base_currency": "NIO",
        "exchange_rate": Decimal("1"),
        "grand_total": Decimal("100"),
        "outstanding_amount": Decimal("100"),
    }
    if party_type == "customer":
        factura = SalesInvoice(
            **comunes,
            document_no=f"SI-2365-{uuid4().hex[:8]}",
            document_type="sales_invoice",
            customer_id=party_id,
            customer_name="Cliente de prueba",
        )
    else:
        factura = PurchaseInvoice(
            **comunes,
            document_no=f"PI-2365-{uuid4().hex[:8]}",
            document_type="purchase_invoice",
            supplier_id=party_id,
            supplier_name="Proveedor de prueba",
        )
    pago = PaymentEntry(
        company="cacao",
        payment_type=payment_type,
        party_type=party_type,
        party_id=party_id,
        posting_date=FECHA,
        received_amount=Decimal("100"),
        paid_amount=Decimal("100"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        document_no=f"PAY-2365-{uuid4().hex[:8]}",
        docstatus=1,
    )
    database.session.add_all([factura, pago])
    database.session.flush()
    account_code = "1105" if ledger_type == "AR" else "2101"
    account_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code=account_code)).scalar_one())
    book = database.session.execute(select(Book).filter_by(entity="cacao", status="activo")).scalars().first()
    for document_type, document_id, document_no, amount in [
        (factura.document_type, str(factura.id), factura.document_no, Decimal("100")),
        ("payment_entry", str(pago.id), pago.document_no, Decimal("-100")),
    ]:
        ledger = ARAPLedgerEntry(
            company="cacao",
            ledger_type=ledger_type,
            party_type=party_type,
            party_id=party_id,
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
        accounting_sign = amount if ledger_type == "AR" else -amount
        gl_entry = GLEntry(
            company="cacao",
            ledger_id=book.id,
            account_id=account_id,
            party_type=party_type,
            party_id=party_id,
            posting_date=FECHA,
            voucher_type=document_type,
            voucher_id=document_id,
            debit=max(accounting_sign, Decimal("0")),
            credit=max(-accounting_sign, Decimal("0")),
        )
        database.session.add(gl_entry)
        database.session.flush()
        _add_book_entry(ledger, book=book, amount=amount, gl_entry=gl_entry)
        database.session.add(
            ARAPOpenItem(
                company="cacao",
                ledger_type=ledger_type,
                party_type=party_type,
                party_id=party_id,
                account_id=account_id,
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
    return str(factura.id), str(pago.id), party_id


def _cliente(app) -> Any:
    """Autentica al administrador sobre la app aislada."""
    client = app.test_client()
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client


def _payload(party_type: str, factura_id: str, pago_id: str, party_id: str, monto: str) -> dict:
    """Construye el payload de conciliación para AR o AP."""
    return {
        "company": "cacao",
        "party_type": party_type,
        "party_id": party_id,
        "allocation_date": FECHA.isoformat(),
        "lines": [
            {
                "payment_id": pago_id,
                "reference_type": "sales_invoice" if party_type == "customer" else "purchase_invoice",
                "reference_id": factura_id,
                "allocated_amount": monto,
            }
        ],
    }


def _post(client: Any, payload: dict):
    """Envía el formulario HTTP usado por la interfaz de conciliación."""
    return client.post(PATH, data={"payment_reconciliation_payload": json.dumps(payload)})


def _snapshot(app, factura_id: str, pago_id: str) -> dict:
    """Captura toda la evidencia económica que no debe cambiar en un replay."""
    with app.app_context():
        reconciliaciones = database.session.execute(select(Reconciliation).order_by(Reconciliation.id)).scalars().all()
        referencias = database.session.execute(select(PaymentReference).order_by(PaymentReference.id)).scalars().all()
        relaciones = database.session.execute(select(DocumentRelation).order_by(DocumentRelation.id)).scalars().all()
        arap = database.session.execute(select(ARAPLedgerEntry).order_by(ARAPLedgerEntry.id)).scalars().all()
        gl = database.session.execute(select(GLEntry).order_by(GLEntry.id)).scalars().all()
        factura = database.session.get(SalesInvoice, factura_id) or database.session.get(PurchaseInvoice, factura_id)
        pago = database.session.get(PaymentEntry, pago_id)
        return {
            "reconciliaciones": [
                (row.id, row.company, row.party_id, row.recon_type, row.recon_date) for row in reconciliaciones
            ],
            "referencias": [
                (
                    row.id,
                    row.payment_id,
                    row.reference_id,
                    row.allocated_amount,
                    row.payment_amount,
                )
                for row in referencias
            ],
            "relaciones": [
                (row.id, row.source_type, row.source_id, row.target_type, row.target_id, row.target_item_id, row.status)
                for row in relaciones
            ],
            "arap": [
                (
                    row.id,
                    row.ledger_type,
                    row.event_type,
                    row.document_type,
                    row.document_id,
                    row.document_amount,
                )
                for row in arap
            ],
            "gl": [(row.id, row.voucher_type, row.voucher_id, row.account_id, row.debit, row.credit) for row in gl],
            "saldo_factura": factura.outstanding_amount,
            "saldo_pago": compute_payment_unallocated_amount(pago),
        }


@pytest.mark.parametrize("party_type", ["customer", "supplier"], ids=["AR", "AP"])
def test_replay_http_identico_y_modificado_devuelve_409_sin_evidencia_parcial(entorno_contable_aislado, party_type):
    """Una relación activa bloquea ambos reenvíos y revierte la Reconciliation nueva."""
    app = entorno_contable_aislado.app
    with app.app_context():
        factura_id, pago_id, party_id = _escenario(party_type)
    client = _cliente(app)

    primera = _post(client, _payload(party_type, factura_id, pago_id, party_id, "25"))

    assert primera.status_code == 302
    antes = _snapshot(app, factura_id, pago_id)
    assert len(antes["reconciliaciones"]) == 1
    assert len(antes["referencias"]) == 1
    assert len(antes["relaciones"]) == 1
    assert antes["saldo_factura"] == Decimal("75")
    assert antes["saldo_pago"] == Decimal("75")

    for monto in ("25", "30"):
        respuesta = _post(client, _payload(party_type, factura_id, pago_id, party_id, monto))

        assert respuesta.status_code == 409
        assert "ya está aplicado a este pago" in respuesta.get_data(as_text=True)
        assert _snapshot(app, factura_id, pago_id) == antes
