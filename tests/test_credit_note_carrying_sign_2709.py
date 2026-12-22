# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2709: el saldo a favor de una nota de crédito se valora en positivo.

En un libro funcional distinto de la moneda del documento, `_document_carrying_value_in_ledger`
normalizaba la cuenta por pagar de una nota de crédito como si fuera una factura
normal y devolvía un saldo negativo. Ese saldo alimentaba una diferencia
cambiaria ficticia y el pro-forma del reembolso no balanceaba.
"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from sqlalchemy import select

from cacao_accounting.accounting_engine.gl_posting_builder import _payment_open_balance_in_ledger
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Book,
    CompanyDefaultAccount,
    DocumentRelation,
    FiscalYear,
    GLEntry,
    Party,
    PaymentEntry,
    PaymentReference,
    PurchaseInvoice,
    database,
)

FECHA = date(2026, 5, 15)


def _usd_book() -> Book:
    """Crea un libro funcional en USD para el escenario."""
    book = Book(
        entity="cacao",
        code=f"USD{uuid4().hex[:6]}",
        name="Libro USD QA",
        status="activo",
        is_primary=False,
        currency="USD",
    )
    database.session.add(book)
    database.session.flush()
    return book


def _refund_fixture() -> tuple[PaymentEntry, PaymentReference, Book]:
    """Reproduce la forma real de una NC de compra aplicada a un reembolso."""
    supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    payable = database.session.get(Accounts, defaults.default_payable)
    expense = database.session.get(Accounts, defaults.default_expense)
    fiscal_year = database.session.execute(select(FiscalYear).filter_by(id="FY2026")).scalar_one()
    period = database.session.execute(select(AccountingPeriod).filter_by(id="P2026-05")).scalar_one()
    book = _usd_book()
    suffix = uuid4().hex[:8]

    note = PurchaseInvoice(
        company="cacao",
        supplier_id=supplier.id,
        supplier_name=supplier.name,
        document_type="purchase_credit_note",
        document_no=f"NC-2709-{suffix}",
        posting_date=FECHA,
        docstatus=1,
        is_return=True,
        total=Decimal("100"),
        grand_total=Decimal("100"),
        base_total=Decimal("100"),
        base_grand_total=Decimal("100"),
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
    )
    payment = PaymentEntry(
        company="cacao",
        payment_type="receive",
        party_type="supplier",
        party_id=supplier.id,
        posting_date=FECHA,
        paid_amount=Decimal("0"),
        received_amount=Decimal("100"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        document_no=f"BREC-2709-{suffix}",
    )
    database.session.add_all([note, payment])
    database.session.flush()

    for account, debit, credit in ((payable, Decimal("2.70"), Decimal("0")), (expense, Decimal("0"), Decimal("2.70"))):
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
                account_currency="USD",
                company_currency="USD",
                exchange_rate=Decimal("1"),
                party_type="supplier" if account is payable else None,
                party_id=supplier.id if account is payable else None,
                voucher_type="purchase_invoice",
                voucher_id=note.id,
                fiscal_year_id=fiscal_year.id,
                accounting_period_id=period.id,
            )
        )
    reference = PaymentReference(
        payment_id=payment.id,
        reference_type="purchase_invoice",
        flow_source_type="purchase_credit_note",
        reference_id=str(note.id),
        allocated_amount=Decimal("100"),
        payment_amount=Decimal("100"),
        outstanding_amount=Decimal("100"),
        total_amount=Decimal("100"),
        currency="NIO",
        payment_currency="NIO",
        party_type="supplier",
        party_id=supplier.id,
        company="cacao",
    )
    database.session.add(reference)
    database.session.flush()
    database.session.add(
        DocumentRelation(
            source_type="purchase_credit_note",
            source_id=str(note.id),
            target_type="payment_entry",
            target_id=str(payment.id),
            target_item_id=str(reference.id),
            company="cacao",
            qty=Decimal("100"),
            amount=Decimal("100"),
            relation_type="payment_allocation",
            status="active",
        )
    )
    database.session.flush()
    return payment, reference, book


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_saldo_de_nota_de_credito_es_magnitud_positiva(request, environment_fixture):
    """El carry de una NC no debe entrar negativo al cálculo de liquidación."""
    app = request.getfixturevalue(environment_fixture).app
    with app.app_context():
        payment, reference, book = _refund_fixture()

        balance = _payment_open_balance_in_ledger(payment, "USD", book.id)

        assert reference.flow_source_type == "purchase_credit_note"
        assert balance == Decimal("2.70")


@pytest.mark.parametrize(
    "environment_fixture",
    ["entorno_contable_aislado", "entorno_contable_postgresql"],
    ids=["sqlite", "postgresql"],
)
def test_proforma_de_reembolso_balancea_en_libro_usd(request, environment_fixture):
    """El reembolso contra NC no debe generar una diferencia cambiaria ficticia."""
    from cacao_accounting.accounting_engine.document_builders import build_calculation_context
    from cacao_accounting.accounting_engine.gl_posting_builder import _proforma_for_ledger
    from cacao_accounting.accounting_engine.orchestrator.event_orchestrator import BusinessEventOrchestrator
    from cacao_accounting.contabilidad.posting_service import LedgerContext

    app = request.getfixturevalue(environment_fixture).app
    with app.app_context():
        payment, _, book = _refund_fixture()
        bank = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        payment.paid_from_account_id = bank.id
        payment.base_received_amount = Decimal("100")
        database.session.flush()

        context = build_calculation_context(payment)
        assert context is not None
        proforma = BusinessEventOrchestrator().handle_event(context)["proforma"]
        ledger_context = LedgerContext(
            company="cacao",
            posting_date=FECHA,
            ledger_id=book.id,
            voucher_type="payment_entry",
            voucher_id=str(payment.id),
            document_no=payment.document_no,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="NIO",
            company_currency="USD",
            document_base_currency="NIO",
            exchange_rate=Decimal("0.027027027"),
            document_remarks=None,
        )

        result = _proforma_for_ledger(payment, context, proforma, ledger_context)

        debit = sum((line.debit for line in result.lines), Decimal("0"))
        credit = sum((line.credit for line in result.lines), Decimal("0"))
        assert debit == credit
