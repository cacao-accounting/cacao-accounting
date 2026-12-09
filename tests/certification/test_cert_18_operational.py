# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

"""CERT-18: recuperacion en periodo abierto tras un cierre fallido.

Reproduce el escenario reportado en #2538: un pago se registra en el
periodo A, el periodo se cierra y la anulacion del pago se rechaza. En el
periodo B se recupera la operacion con un reembolso real del proveedor y una
nota de debito vinculada a la factura origen. Al finalizar, el saldo cacheado
de la factura origen debe coincidir con el saldo del ledger AP/AR.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import re
from uuid import uuid4

from sqlalchemy import func, select

from cacao_accounting.database import (
    ARAPLedgerEntry,
    ARAPOpenItem,
    AccountingPeriod,
    GLEntry,
    PaymentEntry,
    PurchaseInvoice,
    database,
)
from cacao_accounting.document_flow.payment import compute_outstanding_amount
from tests.test_ar_credit_note_http_2438 import (
    _client,
    _create_ap_invoice,
    _create_ap_debit_note,
    _create_checkbook_account,
    _prepare_ap,
)


def _active_gl_count(voucher_id: str) -> int:
    """Cuenta las lineas GL activas de un comprobante."""
    count = database.session.scalar(
        select(func.count()).select_from(GLEntry).where(GLEntry.voucher_id == voucher_id, GLEntry.is_cancelled.is_(False))
    )
    return int(count or 0)


def _post_supplier_money(
    client,
    supplier_id: str,
    account_id: str,
    *,
    payment_type: str,
    posting_date: str,
    amount: str,
    reference_id: str,
    allocated_amount: str,
) -> str:
    """Registra y aprueba un pago o reembolso AP por las rutas publicas."""
    payload = {
        "company": "cacao",
        "payment_type": payment_type,
        "bank_account_id": account_id,
        "mode_of_payment": "transfer",
        "posting_date": posting_date,
        "paid_amount": amount,
        "currency": "NIO",
        "party_type": "supplier",
        "party_id": supplier_id,
        "lines": [
            {
                "reference_type": "purchase_invoice",
                "reference_id": reference_id,
                "allocated_amount": allocated_amount,
                "payment_exchange_rate": "1",
            }
        ],
    }
    response = client.post("/cash_management/payment/new", data={"payment_payload": json.dumps(payload)})
    assert response.status_code == 302, response.get_data(as_text=True)
    match = re.search(r"/payment/([^/?#]+)", response.headers["Location"])
    assert match is not None
    payment_id = match.group(1)
    submitted = client.post(f"/cash_management/payment/{payment_id}/submit", follow_redirects=False)
    assert submitted.status_code == 302
    with client.session_transaction() as session:
        submit_flashes = session.get("_flashes", [])
    with client.application.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 1, submit_flashes
    return payment_id


def _create_period(period_id: str, name: str, start: date, end: date, *, is_closed: bool) -> None:
    """Crea un periodo mensual vinculado al ejercicio fiscal 2026."""
    database.session.add(
        AccountingPeriod(
            id=period_id,
            entity="cacao",
            fiscal_year_id="FY2026",
            name=name,
            status="closed" if is_closed else "open",
            enabled=True,
            is_closed=is_closed,
            start=start,
            end=end,
        )
    )


def test_cert_18_2586b_pago_en_periodo_cerrado_y_recuperacion_en_periodo_b(
    entorno_contable_sqlite_persistente,
):
    """La anulacion en periodo cerrado falla y la recuperacion deja saldos reconciliados."""
    entorno = entorno_contable_sqlite_persistente
    app = entorno.app
    app.config["MODO_ESCRITORIO"] = True
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    suffix = uuid4().hex[:8].upper()
    recovery_date = "2026-04-15"

    seed = _prepare_ap(app, suffix)
    account = _create_checkbook_account(app, suffix)
    client = _client(app, seed)

    with app.app_context():
        _create_period(f"P2026-03-{suffix}", f"Marzo CERT-18 {suffix}", date(2026, 3, 1), date(2026, 3, 31), is_closed=False)
        _create_period(f"P2026-04-{suffix}", f"Abril CERT-18 {suffix}", date(2026, 4, 1), date(2026, 4, 30), is_closed=False)
        database.session.commit()

    invoice_id = _create_ap_invoice(client, seed, f"CERT18-INV-{suffix}", Decimal("1000"), "2026-03-15")
    payment_id = _post_supplier_money(
        client,
        seed["supplier_id"],
        account["bank_account_id"],
        payment_type="pay",
        posting_date="2026-03-16",
        amount="1000",
        reference_id=invoice_id,
        allocated_amount="1000",
    )

    with app.app_context():
        period_a = database.session.get(AccountingPeriod, f"P2026-03-{suffix}")
        assert period_a is not None
        period_a.is_closed = True
        period_a.status = "closed"
        database.session.commit()

        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert invoice is not None
        assert Decimal(str(invoice.outstanding_amount)) == Decimal("0")
        assert ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id) == Decimal("0")
        invoice_gl_before = _active_gl_count(invoice_id)
        payment_gl_before = _active_gl_count(payment_id)

    closed_cancel = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "CERT-18 cierre A"},
        follow_redirects=True,
    )
    assert closed_cancel.status_code in {200, 400}
    body = closed_cancel.get_data(as_text=True).lower()
    with client.session_transaction() as session:
        cancel_flashes = session.get("_flashes", [])
    assert "periodo contable cerrado" in body, cancel_flashes

    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        assert payment is not None and payment.docstatus == 1
        assert invoice is not None
        assert _active_gl_count(invoice_id) == invoice_gl_before
        assert _active_gl_count(payment_id) == payment_gl_before

    # Recuperacion en el periodo B: el proveedor reembolsa el pago y se
    # registra una nota de debito vinculada a la factura origen.
    _post_supplier_money(
        client,
        seed["supplier_id"],
        account["bank_account_id"],
        payment_type="receive",
        posting_date=recovery_date,
        amount="1000",
        reference_id=invoice_id,
        allocated_amount="0",
    )
    debit_note_id = _create_ap_debit_note(client, seed, invoice_id, f"CERT18-DN-{suffix}", recovery_date)

    with app.app_context():
        invoice = database.session.get(PurchaseInvoice, invoice_id)
        debit_note = database.session.get(PurchaseInvoice, debit_note_id)
        assert invoice is not None and debit_note is not None

        invoice_ledger = ARAPLedgerEntry.document_balance("purchase_invoice", invoice_id)
        debit_ledger = ARAPLedgerEntry.document_balance("purchase_debit_note", debit_note_id)

        # El ledger AP/AR es la fuente de verdad del saldo documental.
        assert invoice_ledger == Decimal("0.0000")
        assert debit_ledger == Decimal("1000.0000")

        # El cache del documento origen no debe divergir del ledger.
        assert Decimal(str(invoice.outstanding_amount)) == invoice_ledger
        assert compute_outstanding_amount(invoice) == invoice_ledger
        invoice_open = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="purchase_invoice", document_id=invoice_id)
        ).scalar_one()
        assert invoice_open.unallocated_amount == Decimal("0.00000000")

        assert compute_outstanding_amount(debit_note) == debit_ledger
        debit_open = database.session.execute(
            select(ARAPOpenItem).filter_by(document_type="purchase_debit_note", document_id=debit_note_id)
        ).scalar_one()
        assert debit_open.unallocated_amount == Decimal("1000.00000000")
