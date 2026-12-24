# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1569: el neteo valora el anticipo en su propia moneda."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import cancel_document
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
    PurchaseInvoice,
    SalesInvoice,
    User,
    database,
)
from cacao_accounting.document_flow import payment as payment_module
from cacao_accounting.document_flow.payment import (
    apply_advance_to_invoice,
    apply_payment_reconciliation,
    compute_outstanding_amount,
    compute_payment_unallocated_amount,
)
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


def _prepare_purchase_invoice_and_advance() -> tuple[PurchaseInvoice, PaymentEntry, str, list[Book], str]:
    """Create a posted AP invoice and supplier advance in every active book."""
    suffix = uuid4().hex[:8]
    defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    payable = database.session.get(Accounts, defaults.default_payable)
    supplier = database.session.execute(database.select(Party).filter_by(code="PRV001")).scalar_one()
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    fiscal_year = database.session.execute(database.select(FiscalYear).filter_by(id="FY2026")).scalar_one()
    period = database.session.execute(database.select(AccountingPeriod).filter_by(id="P2026-05")).scalar_one()
    books = database.session.scalars(
        database.select(Book)
        .where(Book.entity == "cacao", Book.status == "activo")
        .order_by(Book.is_primary.desc(), Book.code)
    ).all()
    advance = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1201")).scalar_one_or_none()
    if advance is None:
        advance = Accounts(
            entity="cacao",
            code="1201",
            name="Anticipos a proveedores",
            classification="asset",
            account_type="supplier_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(advance)
        database.session.flush()
    expense = database.session.get(Accounts, defaults.default_expense)
    bank = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    defaults.supplier_advance_account_id = advance.id
    defaults.apply_advances_automatically = True

    invoice = PurchaseInvoice(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        document_type="purchase_invoice",
        document_no=f"PI-ADV-{suffix}",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
        base_grand_total=Decimal("100"),
        base_outstanding_amount=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    payment = PaymentEntry(
        company="cacao",
        payment_type="pay",
        party_type="supplier",
        party_id=supplier.id,
        posting_date=date(2026, 5, 15),
        paid_amount=Decimal("100"),
        received_amount=Decimal("100"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        is_advance=True,
        document_no=f"ADV-AP-{suffix}",
        created_by=admin.id,
    )
    database.session.add_all([invoice, payment])
    database.session.flush()
    for book in books:
        source_entries = [
            (payable, Decimal("0"), Decimal("100"), "purchase_invoice", invoice.id),
            (expense, Decimal("100"), Decimal("0"), "purchase_invoice", invoice.id),
            (advance, Decimal("100"), Decimal("0"), "payment_entry", payment.id),
            (bank, Decimal("0"), Decimal("100"), "payment_entry", payment.id),
        ]
        for account, debit, credit, voucher_type, voucher_id in source_entries:
            database.session.add(
                GLEntry(
                    posting_date=date(2026, 5, 15),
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
                    party_type="supplier" if account in (payable, advance) else None,
                    party_id=supplier.id if account in (payable, advance) else None,
                    is_advance=voucher_type == "payment_entry",
                    voucher_type=voucher_type,
                    voucher_id=voucher_id,
                    fiscal_year_id=fiscal_year.id,
                    accounting_period_id=period.id,
                )
            )
    database.session.commit()
    return invoice, payment, advance.id, books, payable.id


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


@pytest.mark.parametrize(("allocated", "book_value"), [(Decimal("40"), Decimal("1460")), (Decimal("100"), Decimal("3650"))])
def test_cancelar_anticipo_aplicado_reconcilia_gl_y_reabre_factura(entorno_contable_aislado, allocated, book_value):
    """Canceling an applied advance must reverse its settlement journal too."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, payment, advance_account_id, books, receivable_id = _prepare_usd_invoice_and_nio_advance()
        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_advance_to_invoice(
                payment.id,
                invoice.id,
                allocated,
                date(2026, 5, 20),
                exchange_rate=Decimal("36.5"),
            )
        database.session.flush()
        original_payment_entries = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "payment_entry",
                GLEntry.voucher_id == payment.id,
            )
        ).all()
        settlement = database.session.execute(
            database.select(ComprobanteContable).filter_by(memo="Neteo de anticipo contra factura")
        ).scalar_one()
        settlement_entries_before = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == settlement.id,
            )
        ).all()
        assert len(settlement_entries_before) == 2 * len(books)
        for book in books:
            book_settlement = [entry for entry in settlement_entries_before if entry.ledger_id == book.id]
            assert sum((entry.debit for entry in book_settlement), Decimal("0")) == book_value
            assert sum((entry.credit for entry in book_settlement), Decimal("0")) == book_value
        assert compute_outstanding_amount(invoice) == Decimal("100") - allocated

        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            cancel_document(payment, reason="Cancelación de prueba", actor_user_id=actor.id)

        active_receivable_entries = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.company == "cacao",
                GLEntry.account_id == receivable_id,
                GLEntry.is_reversal.is_(False),
                GLEntry.is_cancelled.is_(False),
            )
        ).all()
        for book in books:
            open_receivable = sum(
                (entry.debit - entry.credit for entry in active_receivable_entries if entry.ledger_id == book.id), Decimal("0")
            )
            assert open_receivable == Decimal("3650")

        assert compute_outstanding_amount(invoice) == Decimal("100")
        assert invoice.outstanding_amount == Decimal("100")

        advance_entries = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.company == "cacao",
                GLEntry.account_id == advance_account_id,
                GLEntry.ledger_id.in_([book.id for book in books]),
                GLEntry.is_reversal.is_(False),
                GLEntry.is_cancelled.is_(False),
            )
        ).all()
        for book in books:
            book_balance = sum(
                (entry.debit - entry.credit for entry in advance_entries if entry.ledger_id == book.id), Decimal("0")
            )
            assert book_balance == Decimal("0"), [
                (entry.voucher_type, entry.debit, entry.credit, entry.is_cancelled, entry.is_reversal)
                for entry in advance_entries
                if entry.ledger_id == book.id
            ]
        settlement_after = database.session.get(ComprobanteContable, settlement.id)
        assert settlement_after is not None and settlement_after.status == "cancelled"
        settlement_entries_after = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == settlement.id,
            )
        ).all()
        assert len(settlement_entries_after) == 2 * len(settlement_entries_before)
        assert all(entry.is_cancelled for entry in settlement_entries_before)
        assert all(
            entry.is_reversal
            for entry in settlement_entries_after
            if entry.id not in {row.id for row in settlement_entries_before}
        )
        settlement_relation = database.session.execute(
            database.select(DocumentRelation).where(
                DocumentRelation.source_type == "payment_entry",
                DocumentRelation.source_id == payment.id,
                DocumentRelation.target_type == "journal_entry",
                DocumentRelation.target_id == settlement.id,
                DocumentRelation.relation_type == "advance_settlement",
            )
        ).scalar_one()
        assert settlement_relation.status == "reverted"
        assert original_payment_entries


def test_conciliacion_de_anticipo_publica_neteo_ap_en_gl(entorno_contable_aislado):
    """Reconciling a posted supplier advance must publish its AP settlement journal."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, payment, advance_id, books, payable_id = _prepare_purchase_invoice_and_advance()

        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_payment_reconciliation(
                company="cacao",
                party_type="supplier",
                party_id=payment.party_id,
                allocation_date=date(2026, 5, 20),
                lines=[
                    {
                        "payment_id": payment.id,
                        "flow_source_type": "purchase_invoice",
                        "reference_id": invoice.id,
                        "allocated_amount": "40",
                    }
                ],
            )
        database.session.flush()

        journals = database.session.scalars(
            database.select(ComprobanteContable).filter_by(memo="Neteo de anticipo contra factura")
        ).all()
        assert len(journals) == 1
        assert journals[0].status == "submitted"
        settlement_entries = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == journals[0].id,
            )
        ).all()
        assert len(settlement_entries) == 2 * len(books)
        for book in books:
            book_entries = [entry for entry in settlement_entries if entry.ledger_id == book.id]
            debit = next(entry for entry in book_entries if entry.account_id == payable_id)
            credit = next(entry for entry in book_entries if entry.account_id == advance_id)
            assert (debit.debit, debit.credit) == (Decimal("40"), Decimal("0"))
            assert (credit.debit, credit.credit) == (Decimal("0"), Decimal("40"))


def test_cancelar_anticipo_proveedor_revierte_el_neteo_ap(entorno_contable_aislado):
    """The payable side restores AP and clears the supplier advance on cancellation."""
    app = entorno_contable_aislado.app
    with app.app_context():
        invoice, payment, advance_id, books, payable_id = _prepare_purchase_invoice_and_advance()
        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_advance_to_invoice(payment.id, invoice.id, Decimal("40"), date(2026, 5, 20))
        settlement = database.session.execute(
            database.select(ComprobanteContable).filter_by(memo="Neteo de anticipo contra factura")
        ).scalar_one()
        assert settlement.status == "submitted"

        with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
            cancel_document(payment, reason="Cancelación de prueba AP", actor_user_id=actor.id)

        active_payable_entries = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.company == "cacao",
                GLEntry.account_id == payable_id,
                GLEntry.is_reversal.is_(False),
                GLEntry.is_cancelled.is_(False),
            )
        ).all()
        active_advance_entries = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.company == "cacao",
                GLEntry.account_id == advance_id,
                GLEntry.is_reversal.is_(False),
                GLEntry.is_cancelled.is_(False),
            )
        ).all()
        for book in books:
            payable_balance = sum(
                (entry.credit - entry.debit for entry in active_payable_entries if entry.ledger_id == book.id), Decimal("0")
            )
            advance_balance = sum(
                (entry.debit - entry.credit for entry in active_advance_entries if entry.ledger_id == book.id), Decimal("0")
            )
            assert payable_balance == Decimal("100")
            assert advance_balance == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("100")
        assert invoice.outstanding_amount == Decimal("100")
        assert database.session.get(ComprobanteContable, settlement.id).status == "cancelled"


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


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_conciliacion_de_anticipo_publica_el_neteo_en_gl(request, environment_fixture):
    """#2704: aplicar el anticipo desde conciliación debe asentar el neteo en GL."""
    app = request.getfixturevalue(environment_fixture).app
    with app.app_context():
        invoice, payment, advance_account_id, books, payable_id = _prepare_purchase_invoice_and_advance()
        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_payment_reconciliation(
                company="cacao",
                party_type="supplier",
                party_id=payment.party_id,
                allocation_date=date(2026, 5, 20),
                lines=[
                    {
                        "payment_id": payment.id,
                        "flow_source_type": "purchase_invoice",
                        "reference_id": invoice.id,
                        "allocated_amount": "100",
                        "payment_amount": "100",
                    }
                ],
            )
        database.session.flush()

        journal = database.session.execute(
            database.select(ComprobanteContable).filter_by(memo="Neteo de anticipo contra factura")
        ).scalar_one()
        lines = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == journal.id,
            )
        ).all()
        assert len(lines) == 2 * len(books)
        for book in books:
            book_lines = [entry for entry in lines if entry.ledger_id == book.id]
            payable_line = next(entry for entry in book_lines if entry.account_id == payable_id)
            advance_line = next(entry for entry in book_lines if entry.account_id == advance_account_id)
            assert payable_line.debit == Decimal("100")
            assert advance_line.credit == Decimal("100")
            assert payable_line.party_type == "supplier"
            assert payable_line.party_id == payment.party_id
            assert advance_line.party_type == "supplier"
            assert advance_line.party_id == payment.party_id
            assert sum((entry.debit - entry.credit for entry in book_lines), Decimal("0")) == Decimal("0")
        assert compute_outstanding_amount(invoice) == Decimal("0")
        assert compute_payment_unallocated_amount(payment) == Decimal("0")


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_conciliacion_de_anticipo_cliente_publica_el_neteo_en_gl(request, environment_fixture):
    """#2704: el neteo del anticipo de cliente también se asienta en GL."""
    app = request.getfixturevalue(environment_fixture).app
    with app.app_context():
        invoice, payment, advance_account_id, books, receivable_id = _prepare_usd_invoice_and_nio_advance()
        actor = database.session.get(User, payment.created_by)
        assert actor is not None
        with audit_actor(actor.id, actor.name):
            apply_payment_reconciliation(
                company="cacao",
                party_type="customer",
                party_id=payment.party_id,
                allocation_date=date(2026, 5, 20),
                lines=[
                    {
                        "payment_id": payment.id,
                        "flow_source_type": "sales_invoice",
                        "reference_id": invoice.id,
                        "allocated_amount": "100",
                        "payment_amount": "3650",
                        "exchange_rate": "36.5",
                    }
                ],
            )
        database.session.flush()

        journal = database.session.execute(
            database.select(ComprobanteContable).filter_by(memo="Neteo de anticipo contra factura")
        ).scalar_one()
        lines = database.session.scalars(
            database.select(GLEntry).where(
                GLEntry.voucher_type == "journal_entry",
                GLEntry.voucher_id == journal.id,
            )
        ).all()
        assert len(lines) == 2 * len(books)
        for book in books:
            book_lines = [entry for entry in lines if entry.ledger_id == book.id]
            advance_line = next(entry for entry in book_lines if entry.account_id == advance_account_id)
            receivable_line = next(entry for entry in book_lines if entry.account_id == receivable_id)
            assert advance_line.debit == Decimal("3650")
            assert receivable_line.credit == Decimal("3650")
            assert advance_line.party_type == "customer"
            assert advance_line.party_id == payment.party_id
            assert receivable_line.party_type == "customer"
            assert receivable_line.party_id == payment.party_id
            assert sum((entry.debit - entry.credit for entry in book_lines), Decimal("0")) == Decimal("0")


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
