# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1042: user-controlled memo text cannot bypass currency balance checks."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.accounting_engine.common.context import AccountingReferences, CalculationContext, SettlementResult
from cacao_accounting.accounting_engine.orchestrator.mapper import AccountingMapper
from cacao_accounting.contabilidad.journal_service import JournalValidationError, create_journal_draft, submit_journal
from cacao_accounting.contabilidad.posting_service import (
    GLEntryParams,
    LedgerContext,
    _assert_entries_balance,
    _create_gl_entry,
    _create_payment_transfer_entries,
)
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    Book,
    CompanyDefaultAccount,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    Party,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _admin_and_customer() -> tuple[str, str]:
    """Return seeded identities used by the real journal posting path."""
    admin_id = database.session.execute(select(User.id).filter_by(user="admin")).scalar_one()
    customer_id = database.session.execute(select(Party.id).filter_by(code="CLI001")).scalar_one()
    return str(admin_id), str(customer_id)


def _postable_unbalanced_currency_journal(memo: str, user_id: str, customer_id: str):
    """Create a draft balanced in NIO but unbalanced in USD by distinct line rates."""
    return create_journal_draft(
        {
            "company": "cacao",
            "posting_date": FECHA.isoformat(),
            "books": ["DEFAULT_BOOK"],
            "transaction_currency": "NIO",
            "base_currency": "NIO",
            "exchange_rate": "1",
            "lines": [
                {
                    "order": 1,
                    "account": "1105",
                    "debit": "100",
                    "credit": "",
                    "currency": "USD",
                    "exchange_rate": "2",
                    "party_type": "customer",
                    "party": customer_id,
                    "remarks": memo,
                },
                {
                    "order": 2,
                    "account": "1105",
                    "debit": "",
                    "credit": "50",
                    "currency": "USD",
                    "exchange_rate": "4",
                    "party_type": "customer",
                    "party": customer_id,
                },
            ],
        },
        user_id=user_id,
        assign_identifier=False,
    )


@pytest.mark.parametrize("memo", ["Diferencia cambiaria", "Exchange Difference"])
def test_user_memo_cannot_bypass_currency_balance_or_post_gl(entorno_contable_aislado, memo):
    """The reported user memo is rejected and leaves the committed journal as a draft."""
    with entorno_contable_aislado.app.app_context():
        user_id, customer_id = _admin_and_customer()
        journal = _postable_unbalanced_currency_journal(memo, user_id, customer_id)

        with pytest.raises(JournalValidationError, match="moneda de transacción"):
            submit_journal(journal.id, user_id=user_id)

        database.session.refresh(journal)
        assert journal.status == "draft"
        assert database.session.execute(select(GLEntry.id).where(GLEntry.voucher_id == journal.id)).all() == []


def _seed_transfer_defaults() -> tuple[str, str, str]:
    """Prepare real USD and NIO bank legs plus a configured FX loss account."""
    loss_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    source_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1101")).scalar_one()
    target_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalars().first()
    if defaults is None:
        defaults = CompanyDefaultAccount(company="cacao")
        database.session.add(defaults)
    defaults.exchange_loss_account_id = str(loss_account.id)

    usd_rate = (
        database.session.execute(select(ExchangeRate).filter_by(origin="USD", destination="NIO", date=FECHA)).scalars().first()
    )
    if usd_rate is None:
        database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36.5"), date=FECHA))
    else:
        usd_rate.rate = Decimal("36.5")

    bank = Bank(name=f"Bank 1042 {uuid4().hex[:6]}")
    database.session.add(bank)
    database.session.flush()
    source = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="USD 1042",
        account_no=f"USD-{uuid4().hex[:6]}",
        currency="USD",
        gl_account_id=str(source_account.id),
        is_active=True,
    )
    target = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="NIO 1042",
        account_no=f"NIO-{uuid4().hex[:6]}",
        currency="NIO",
        gl_account_id=str(target_account.id),
        is_active=True,
    )
    database.session.add_all([source, target])
    database.session.flush()
    payment = PaymentEntry(
        company="cacao",
        payment_type="internal_transfer",
        bank_account_id=source.id,
        target_bank_account_id=target.id,
        posting_date=FECHA,
        paid_amount=Decimal("100"),
        received_amount=Decimal("3600"),
        currency="USD",
        transaction_currency="USD",
        base_currency="NIO",
        exchange_rate=Decimal("36.5"),
        docstatus=1,
        document_no=f"TRF-1042-{uuid4().hex[:6]}",
    )
    database.session.add(payment)
    database.session.flush()
    return str(payment.id), str(source.id), str(target.id)


def test_system_fx_difference_is_marked_by_internal_writer(entorno_contable_aislado):
    """A generated transfer FX line carries an internal marker and remains balance-valid."""
    with entorno_contable_aislado.app.app_context():
        payment_id, source_id, target_id = _seed_transfer_defaults()
        payment = database.session.get(PaymentEntry, payment_id)
        ledger = database.session.execute(select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        assert payment is not None
        context = LedgerContext(
            company="cacao",
            posting_date=FECHA,
            ledger_id=str(ledger.id),
            voucher_type="payment_entry",
            voucher_id=payment_id,
            document_no=payment.document_no,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="NIO",
            document_base_currency="NIO",
            exchange_rate=Decimal("36.5"),
            document_remarks=None,
        )
        entries = _create_payment_transfer_entries(context, payment, Decimal("100"))
        fx_entries = [entry for entry in entries if getattr(entry, "_is_internal_fx_difference", False)]

        assert len(entries) == 3
        assert len(fx_entries) == 1
        assert fx_entries[0].remarks == "Diferencia cambiaria de transferencia interna"
        _assert_entries_balance(entries)


def test_balanced_user_memo_posts_to_books_with_different_currencies(entorno_contable_aislado):
    """A matching memo remains harmless when transaction currency totals balance in each book."""
    with entorno_contable_aislado.app.app_context():
        user_id, customer_id = _admin_and_customer()
        secondary_book = entorno_contable_aislado.book_secondary
        book_ids = {
            str(database.session.execute(select(Book.id).filter_by(code="DEFAULT_BOOK")).scalar_one()),
            str(database.session.execute(select(Book.id).filter_by(code="NIIF")).scalar_one()),
        }
        secondary_book.currency = "USD"
        journal = create_journal_draft(
            {
                "company": "cacao",
                "posting_date": FECHA.isoformat(),
                "books": ["DEFAULT_BOOK", "NIIF"],
                "transaction_currency": "NIO",
                "base_currency": "NIO",
                "exchange_rate": "1",
                "lines": [
                    {
                        "order": 1,
                        "account": "1105",
                        "debit": "100",
                        "currency": "USD",
                        "exchange_rate": "2",
                        "party_type": "customer",
                        "party": customer_id,
                        "remarks": "Exchange Difference",
                    },
                    {
                        "order": 2,
                        "account": "1105",
                        "credit": "100",
                        "currency": "USD",
                        "exchange_rate": "2",
                        "party_type": "customer",
                        "party": customer_id,
                    },
                ],
            },
            user_id=user_id,
            assign_identifier=False,
        )

        submit_journal(journal.id, user_id=user_id)

        entries = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == journal.id)).scalars().all()
        assert len(entries) == 4
        assert {entry.ledger_id for entry in entries} == book_ids


def test_user_memo_does_not_receive_internal_fx_marker(entorno_contable_aislado):
    """Only a typed internal posting parameter can mark an FX line as system-generated."""
    with entorno_contable_aislado.app.app_context():
        account_id = str(database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="1101")).scalar_one())
        entry = _create_gl_entry(
            context=LedgerContext(
                company="cacao",
                posting_date=FECHA,
                ledger_id=None,
                voucher_type="journal_entry",
                voucher_id="journal-1042",
                document_no=None,
                naming_series_id=None,
                accounting_period_id=None,
                fiscal_year_id=None,
                transaction_currency="NIO",
                company_currency="NIO",
                document_base_currency="NIO",
                exchange_rate=Decimal("1"),
                document_remarks=None,
            ),
            params=GLEntryParams(
                account_id=account_id,
                debit=Decimal("1"),
                credit=Decimal("0"),
                entry_remarks="Diferencia cambiaria",
            ),
        )

        assert getattr(entry, "_is_internal_fx_difference", False) is False


def test_orchestrator_marks_only_generated_exchange_lines_as_internal_fx():
    """Generated realized and unrealized FX lines carry origin metadata, independent of descriptions."""
    context = CalculationContext(
        company_id="cacao",
        document_type="payment_entry",
        event_type="payment_confirmed",
        transaction_direction="sales",
        transaction_date=FECHA,
        posting_date=FECHA,
        party_type="customer",
        party_id="CLI001",
        currency="USD",
        company_currency="NIO",
        references=AccountingReferences(
            party_account="receivable-account",
            custom_references={
                "exchange_gain_account_id": "gain-account",
                "exchange_loss_account_id": "loss-account",
                "unrealized_exchange_gain_account_id": "unrealized-gain-account",
                "unrealized_exchange_loss_account_id": "unrealized-loss-account",
            },
        ),
    )

    lines = AccountingMapper()._map_settlement_adjustment_lines(
        context,
        SettlementResult(exchange_difference=Decimal("5"), unrealized_exchange_difference=Decimal("3")),
    )

    assert [line.is_internal_fx_difference for line in lines] == [True, True, False]
