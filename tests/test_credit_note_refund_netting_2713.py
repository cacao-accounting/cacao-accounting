# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2713: conciliar un reembolso abierto contra una nota de crédito publica el neteo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.contabilidad.arap_gl_reconciliation import reconcile_arap_to_gl
from cacao_accounting.contabilidad.arap_ledger_service import _add_book_entry
from cacao_accounting.database import (
    ARAPLedgerBookEntry,
    ARAPLedgerEntry,
    ARAPOpenItem,
    AccountingPeriod,
    Accounts,
    Book,
    CompanyDefaultAccount,
    FiscalYear,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.document_flow.payment import apply_payment_reconciliation, compute_payment_unallocated_amount
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _sales_credit_refund() -> tuple[SalesInvoice, PaymentEntry, str, str]:
    """Crea una NC de venta y un reembolso al cliente con evidencia GL balanceada."""
    suffix = uuid4().hex[:8]
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
    admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    receivable = database.session.get(Accounts, defaults.default_receivable)
    advance = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1202")).scalar_one_or_none()
    if advance is None:
        advance = Accounts(
            entity="cacao",
            code="1202",
            name="Anticipos de clientes",
            classification="liability",
            account_type="customer_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(advance)
        database.session.flush()
    revenue = database.session.execute(select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
    bank = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    defaults.customer_advance_account_id = advance.id
    defaults.apply_advances_automatically = True
    fiscal_year = database.session.execute(select(FiscalYear).filter_by(id="FY2026")).scalar_one()
    period = database.session.execute(select(AccountingPeriod).filter_by(id="P2026-05")).scalar_one()
    books = (
        database.session.execute(
            select(Book).where(Book.entity == "cacao", Book.status == "activo").order_by(Book.is_primary.desc(), Book.code)
        )
        .scalars()
        .all()
    )

    note = SalesInvoice(
        company="cacao",
        customer_id=customer.id,
        customer_name=customer.name,
        document_type="sales_credit_note",
        document_no=f"NCV-2713-{suffix}",
        posting_date=FECHA,
        docstatus=1,
        is_return=True,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
        base_outstanding_amount=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    payment = PaymentEntry(
        company="cacao",
        payment_type="pay",
        party_type="customer",
        party_id=customer.id,
        posting_date=FECHA,
        paid_amount=Decimal("100"),
        received_amount=Decimal("100"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        is_advance=True,
        unallocated_amount=Decimal("100"),
        document_no=f"REF-2713-{suffix}",
        created_by=admin.id,
    )
    database.session.add_all([note, payment])
    database.session.flush()
    for book in books:
        for account, debit, credit, voucher_type, voucher_id, is_advance in (
            (revenue, Decimal("100"), Decimal("0"), "sales_invoice", note.id, False),
            (receivable, Decimal("0"), Decimal("100"), "sales_invoice", note.id, False),
            (advance, Decimal("100"), Decimal("0"), "payment_entry", payment.id, True),
            (bank, Decimal("0"), Decimal("100"), "payment_entry", payment.id, False),
        ):
            database.session.add(
                GLEntry(
                    posting_date=FECHA,
                    company="cacao",
                    ledger_id=book.id,
                    account_id=account.id,
                    account_code=account.code,
                    debit=debit,
                    credit=credit,
                    debit_in_account_currency=debit,
                    credit_in_account_currency=credit,
                    account_currency="NIO",
                    company_currency="NIO",
                    exchange_rate=Decimal("1"),
                    party_type="customer" if account in (receivable, advance) else None,
                    party_id=customer.id if account in (receivable, advance) else None,
                    is_advance=is_advance,
                    voucher_type=voucher_type,
                    voucher_id=voucher_id,
                    fiscal_year_id=fiscal_year.id,
                    accounting_period_id=period.id,
                )
            )
    # Aperturas AR/AP con evidencia de libro para la conciliacion.
    for document_type, document_id, document_no, amount in [
        ("sales_credit_note", str(note.id), note.document_no, Decimal("-100")),
        ("payment_entry", str(payment.id), payment.document_no, Decimal("100")),
    ]:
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
        for book in books:
            target_account = receivable.id if document_type == "sales_credit_note" else advance.id
            gl = database.session.execute(
                select(GLEntry).where(
                    GLEntry.ledger_id == book.id,
                    GLEntry.voucher_type == document_type,
                    GLEntry.voucher_id == document_id,
                    GLEntry.account_id == target_account,
                )
            ).scalar_one_or_none()
            _add_book_entry(ledger, book=book, amount=amount, gl_entry=gl)
        database.session.add(
            ARAPOpenItem(
                company="cacao",
                ledger_type="AR",
                party_type="customer",
                party_id=customer.id,
                account_id=receivable.id if document_type == "sales_credit_note" else advance.id,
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
    return note, payment, advance.id, receivable.id


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_conciliacion_de_reembolso_contra_nota_credito_publica_neteo(request, environment_fixture):
    """El reembolso abierto aplicado a la NC deja pago y nota en cero con neteo GL."""
    app = request.getfixturevalue(environment_fixture).app
    with app.app_context():
        note, payment, advance_id, receivable_id = _sales_credit_refund()
        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_payment_reconciliation(
                company="cacao",
                party_type="customer",
                party_id=payment.party_id,
                allocation_date=FECHA,
                lines=[
                    {
                        "payment_id": payment.id,
                        "flow_source_type": "sales_credit_note",
                        "reference_id": note.id,
                        "allocated_amount": "100",
                        "payment_amount": "100",
                    }
                ],
            )
        database.session.commit()

        reference = database.session.execute(
            select(PaymentReference).filter_by(payment_id=payment.id, reference_id=note.id)
        ).scalar_one()
        assert reference.allocated_amount == Decimal("100")
        assert payment.unallocated_amount == Decimal("0")
        assert compute_payment_unallocated_amount(payment) == Decimal("0")
        assert note.outstanding_amount == Decimal("0")

        settlement_entries = (
            database.session.execute(
                select(GLEntry).where(
                    GLEntry.company == "cacao",
                    GLEntry.account_id.in_([advance_id, receivable_id]),
                    GLEntry.voucher_type == "journal_entry",
                )
            )
            .scalars()
            .all()
        )
        books = {entry.ledger_id for entry in settlement_entries}
        assert books
        for ledger_id in books:
            ledger_lines = [entry for entry in settlement_entries if entry.ledger_id == ledger_id]
            receivable_line = next(entry for entry in ledger_lines if entry.account_id == receivable_id)
            advance_line = next(entry for entry in ledger_lines if entry.account_id == advance_id)
            assert receivable_line.debit == Decimal("100")
            assert advance_line.credit == Decimal("100")
            assert receivable_line.party_type == "customer"
            assert receivable_line.party_id == payment.party_id
            assert advance_line.party_type == "customer"
            assert advance_line.party_id == payment.party_id
            assert sum((entry.debit - entry.credit for entry in ledger_lines), Decimal("0")) == Decimal("0")

        result = reconcile_arap_to_gl(company="cacao", as_of_date=FECHA)
        assert result.is_balanced
