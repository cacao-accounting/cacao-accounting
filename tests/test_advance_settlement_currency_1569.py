# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1569: el neteo valora el anticipo en su propia moneda."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    AccountingPeriod,
    ARAPLedgerEntry,
    Accounts,
    Book,
    CompanyDefaultAccount,
    ComprobanteContable,
    DocumentRelation,
    FiscalYear,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.document_flow import payment as payment_module
from cacao_accounting.document_flow.payment import apply_advance_to_invoice
from cacao_accounting.document_flow.service import DocumentFlowError
from cacao_accounting.internal_control_service import audit_actor


def _prepare_usd_invoice_and_nio_advance() -> tuple[SalesInvoice, PaymentEntry, str, list[Book], str]:
    """Create posted source documents and their balanced GL evidence in each active book."""
    suffix = uuid4().hex[:8]
    advance_account = database.session.execute(
        database.select(Accounts).filter_by(entity="cacao", code="1202")
    ).scalar_one_or_none()
    if advance_account is None:
        advance_account = Accounts(
            entity="cacao",
            code="1202",
            name="Anticipos de clientes",
            classification="liability",
            account_type="customer_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(advance_account)
        database.session.flush()

    defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    receivable = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1105")).scalar_one()
    revenue = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="4101")).scalar_one()
    bank = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    fiscal_year = database.session.execute(database.select(FiscalYear).filter_by(id="FY2026")).scalar_one()
    period = database.session.execute(database.select(AccountingPeriod).filter_by(id="P2026-05")).scalar_one()
    books = (
        database.session.execute(
            database.select(Book)
            .where(Book.entity == "cacao", Book.status == "activo")
            .order_by(Book.is_primary.desc(), Book.code)
        )
        .scalars()
        .all()
    )
    defaults.default_receivable = receivable.id
    defaults.customer_advance_account_id = advance_account.id
    defaults.apply_advances_automatically = True

    invoice = SalesInvoice(
        company="cacao",
        customer_id=customer.id,
        document_type="sales_invoice",
        document_no=f"INV-FX-{suffix}",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("3650"),
        base_grand_total=Decimal("3650"),
        outstanding_amount=Decimal("100"),
        base_outstanding_amount=Decimal("3650"),
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36.5"),
    )
    payment = PaymentEntry(
        company="cacao",
        payment_type="receive",
        party_type="customer",
        party_id=customer.id,
        posting_date=date(2026, 5, 15),
        paid_amount=Decimal("3650"),
        received_amount=Decimal("3650"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        is_advance=True,
        document_no=f"ADV-FX-{suffix}",
        created_by=admin.id,
    )
    database.session.add_all([invoice, payment])
    database.session.flush()

    for book in books:
        source_entries = [
            (receivable, Decimal("3650"), Decimal("0"), Decimal("100"), "USD", "sales_invoice", invoice.id, False),
            (revenue, Decimal("0"), Decimal("3650"), Decimal("3650"), "NIO", "sales_invoice", invoice.id, False),
            (bank, Decimal("3650"), Decimal("0"), Decimal("3650"), "NIO", "payment_entry", payment.id, True),
            (advance_account, Decimal("0"), Decimal("3650"), Decimal("3650"), "NIO", "payment_entry", payment.id, True),
        ]
        for account, debit, credit, account_value, account_currency, voucher_type, voucher_id, is_advance in source_entries:
            database.session.add(
                GLEntry(
                    posting_date=date(2026, 5, 15),
                    company="cacao",
                    ledger_id=book.id,
                    account_id=account.id,
                    account_code=account.code,
                    debit=debit,
                    credit=credit,
                    debit_in_account_currency=account_value if debit else Decimal("0"),
                    credit_in_account_currency=account_value if credit else Decimal("0"),
                    account_currency=account_currency,
                    company_currency="NIO",
                    exchange_rate=Decimal("36.5") if account_currency == "USD" else Decimal("1"),
                    party_type="customer" if account in (receivable, advance_account) else None,
                    party_id=customer.id if account in (receivable, advance_account) else None,
                    is_advance=is_advance,
                    voucher_type=voucher_type,
                    voucher_id=voucher_id,
                    fiscal_year_id=fiscal_year.id,
                    accounting_period_id=period.id,
                )
            )
    database.session.commit()
    return invoice, payment, advance_account.id, books, receivable.id


def test_neteo_multimoneda_publica_lineas_gl_exactas_por_libro(entorno_contable_aislado):
    """A USD 100 invoice and NIO 3650 advance settle at NIO 3650 per book."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, payment, advance_account_id, books, receivable_id = _prepare_usd_invoice_and_nio_advance()
        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_advance_to_invoice(
                payment.id,
                invoice.id,
                Decimal("100"),
                date(2026, 5, 20),
                exchange_rate=Decimal("36.5"),
            )
        database.session.flush()

        journal = database.session.execute(
            database.select(ComprobanteContable).filter_by(memo="Neteo de anticipo contra factura")
        ).scalar_one()
        lines = (
            database.session.execute(
                database.select(GLEntry).where(
                    GLEntry.voucher_type == "journal_entry",
                    GLEntry.voucher_id == journal.id,
                )
            )
            .scalars()
            .all()
        )

        assert len(books) >= 2
        assert len(lines) == 2 * len(books)
        for book in books:
            book_lines = [entry for entry in lines if entry.ledger_id == book.id]
            assert len(book_lines) == 2
            debit = next(entry for entry in book_lines if entry.account_id == advance_account_id)
            credit = next(entry for entry in book_lines if entry.account_id == receivable_id)
            assert (debit.debit, debit.credit) == (Decimal("3650"), Decimal("0"))
            assert (credit.debit, credit.credit) == (Decimal("0"), Decimal("3650"))
            assert sum((entry.debit - entry.credit for entry in book_lines), Decimal("0")) == Decimal("0")


def test_neteo_multimoneda_sin_tasa_no_deja_evidencia(entorno_contable_aislado):
    """A missing cross-currency allocation rate rejects before references or ledger rows."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, payment, _advance_account_id, books, _receivable_id = _prepare_usd_invoice_and_nio_advance()
        before = (
            database.session.execute(database.select(PaymentReference.id).filter_by(payment_id=payment.id)).scalars().all(),
            database.session.execute(
                database.select(DocumentRelation.id).filter_by(target_type="payment_entry", target_id=payment.id)
            )
            .scalars()
            .all(),
            database.session.execute(
                database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id.in_([payment.id, invoice.id]))
            )
            .scalars()
            .all(),
            database.session.execute(database.select(GLEntry.id).where(GLEntry.voucher_id.in_([payment.id, invoice.id])))
            .scalars()
            .all(),
        )
        with pytest.raises(DocumentFlowError, match="tasa positiva"):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("100"), date(2026, 5, 20))
        after = (
            database.session.execute(database.select(PaymentReference.id).filter_by(payment_id=payment.id)).scalars().all(),
            database.session.execute(
                database.select(DocumentRelation.id).filter_by(target_type="payment_entry", target_id=payment.id)
            )
            .scalars()
            .all(),
            database.session.execute(
                database.select(ARAPLedgerEntry.id).where(ARAPLedgerEntry.document_id.in_([payment.id, invoice.id]))
            )
            .scalars()
            .all(),
            database.session.execute(database.select(GLEntry.id).where(GLEntry.voucher_id.in_([payment.id, invoice.id])))
            .scalars()
            .all(),
        )
        assert before[:3] == ([], [], [])
        assert len(before[3]) == 4 * len(books)
        assert after == before


def test_valor_en_libros_del_anticipo_usa_su_moneda(entorno_contable):
    """10 USD al cambio 36 se valoran en 360 NIO, no 12.960 NIO."""
    with entorno_contable.app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao", currency="NIO")).scalars().first()
        payment = PaymentEntry(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            payment_type="receive",
            currency="USD",
            transaction_currency="USD",
            base_currency="NIO",
            exchange_rate=Decimal("36"),
            received_amount=Decimal("10"),
            paid_amount=Decimal("10"),
        )
        database.session.add(payment)
        database.session.flush()

        value = payment_module._allocated_carrying_value(
            payment,
            "account-without-gl",
            "cacao",
            book,
            Decimal("10"),
            date(2026, 5, 15),
        )

    assert value == Decimal("360")
