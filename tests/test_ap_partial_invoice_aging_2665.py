# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""A partially paid AP invoice remains open in subledger and aging (#2665)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import post_document_to_gl
from cacao_accounting.database import (
    ARAPLedgerEntry,
    Accounts,
    Bank,
    BankAccount,
    CompanyDefaultAccount,
    DocumentRelation,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor
from cacao_accounting.reportes.services import AgingFilters, SubledgerFilters, get_aging_report, get_ar_ap_subledger

INVOICE_DATE = date(2026, 5, 15)
PAYMENT_DATE = date(2026, 5, 20)
CUTOFF_DATE = date(2026, 5, 25)


def _bank_account() -> str:
    """Create a company bank account for posting the test payment."""
    bank = Bank(name=f"Banco parcial {uuid4().hex[:8]}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    gl_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta parcial {uuid4().hex[:8]}",
        account_no=f"AP-{uuid4().hex[:8]}",
        currency="NIO",
        gl_account_id=gl_account.id,
    )
    database.session.add(account)
    database.session.flush()
    return str(account.id)


def _posted_invoice(supplier_id: str) -> PurchaseInvoice:
    """Create a posted NIO 1,000 invoice and its AP opening entry."""
    document_no = f"PI-2665-{uuid4().hex[:8]}"
    invoice = PurchaseInvoice(
        company="cacao",
        supplier_id=supplier_id,
        supplier_name="Proveedor de prueba",
        document_no=document_no,
        document_type="purchase_invoice",
        posting_date=INVOICE_DATE,
        docstatus=1,
        status="open",
        total=Decimal("1000"),
        grand_total=Decimal("1000"),
        base_total=Decimal("1000"),
        base_grand_total=Decimal("1000"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    database.session.add(invoice)
    database.session.flush()
    database.session.add(
        ARAPLedgerEntry(
            company="cacao",
            ledger_type="AP",
            party_type="supplier",
            party_id=supplier_id,
            document_type="purchase_invoice",
            document_id=str(invoice.id),
            document_no=document_no,
            posting_date=INVOICE_DATE,
            event_type="opening",
            currency="NIO",
            document_amount=Decimal("1000"),
        )
    )
    database.session.flush()
    return invoice


def _posted_partial_payment(invoice: PurchaseInvoice, bank_account_id: str) -> None:
    """Post a NIO 600 payment allocated to the invoice through GL posting."""
    supplier_id = str(invoice.supplier_id)
    payment = PaymentEntry(
        company="cacao",
        payment_type="pay",
        party_type="supplier",
        party_id=supplier_id,
        bank_account_id=bank_account_id,
        posting_date=PAYMENT_DATE,
        paid_amount=Decimal("600"),
        received_amount=Decimal("600"),
        base_paid_amount=Decimal("600"),
        base_received_amount=Decimal("600"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=0,
        document_no=f"PAY-2665-{uuid4().hex[:8]}",
    )
    database.session.add(payment)
    database.session.flush()
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type="purchase_invoice",
        reference_id=str(invoice.id),
        reference_document_no=invoice.document_no,
        reference_date=INVOICE_DATE,
        allocated_amount=Decimal("600"),
        payment_amount=Decimal("600"),
        total_amount=Decimal("1000"),
        outstanding_amount=Decimal("1000"),
        outstanding_amount_after=Decimal("400"),
        party_type="supplier",
        party_id=supplier_id,
        company="cacao",
        currency="NIO",
        payment_currency="NIO",
    )
    database.session.add(reference)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="purchase_invoice",
            source_id=str(invoice.id),
            target_type="payment_entry",
            target_id=str(payment.id),
            target_item_id=str(reference.id),
            company="cacao",
            qty=Decimal("1"),
            amount=Decimal("600"),
            relation_type="payment_allocation",
            status="active",
        )
    )
    database.session.flush()
    admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    payment.docstatus = 1
    with audit_actor(str(admin.id), "Admin"), approved_execution(payment, str(admin.id)):
        post_document_to_gl(payment)


@pytest.mark.database
def test_partial_ap_invoice_remains_in_subledger_and_aging_reports(entorno_contable_aislado, monkeypatch):
    """The posted 600 payment leaves the invoice's 400 balance visible in both reports."""
    from cacao_accounting.reportes import routes

    app = entorno_contable_aislado.app
    with app.app_context():
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        assert defaults.default_payable
        supplier_id = str(database.session.execute(select(Party.id).filter_by(code="PRV001")).scalar_one())
        invoice = _posted_invoice(supplier_id)
        _posted_partial_payment(invoice, _bank_account())
        database.session.commit()
        invoice_id = str(invoice.id)
        invoice_no = str(invoice.document_no)
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
        auth_version = admin.auth_version

        filters = dict(company="cacao", party_type="supplier", party_id=supplier_id, as_of_date=CUTOFF_DATE)
        subledger = get_ar_ap_subledger(SubledgerFilters(**filters))
        invoice_row = next(row for row in subledger.rows if row.source_id == invoice_id)
        assert invoice_row.values["original_amount"] == Decimal("1000")
        assert invoice_row.values["paid_amount"] == Decimal("600")
        assert invoice_row.values["outstanding_amount"] == Decimal("400")
        aging = get_aging_report(AgingFilters(**filters))
        assert [row.source_id for row in aging.rows] == [invoice_id]
        assert aging.rows[0].values["outstanding_amount"] == Decimal("400")
        assert aging.totals["total"] == Decimal("400")

    monkeypatch.setattr(routes, "_resolve_as_of_date", lambda _company: CUTOFF_DATE)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_auth_version"] = auth_version

    for path in ("accounts-payable", "ap-aging"):
        response = client.get(f"/reports/{path}?company=cacao&party_id={supplier_id}")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert invoice_no in body
        assert "NIO 400.00" in body
        assert "Importe original" in body
        assert "Importe pagado" in body
        assert "Saldo pendiente" in body
        assert "Original Amount" not in body
        assert "Paid Amount" not in body
        assert "Outstanding Amount" not in body
