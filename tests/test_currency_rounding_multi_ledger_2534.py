# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Final GL quantization and book-currency rounding regressions for #2534."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.accounting_engine.common.context import (
    AccountingReferences,
    CalculationContext,
    JournalEntryLineProforma,
    JournalEntryProforma,
)
from cacao_accounting.accounting_engine.gl_posting_builder import _rounding_entries_if_needed
from cacao_accounting.contabilidad.default_accounts import validate_gl_account_usage
from cacao_accounting.contabilidad.posting import PostingError
from cacao_accounting.contabilidad.posting_service import LedgerContext, append_book_rounding_entries
from cacao_accounting.database import Accounts, Book, CompanyDefaultAccount, Entity, GLEntry, database


@pytest.mark.parametrize(("direction", "rounding_side"), [("purchase", "credit"), ("sales", "debit")])
def test_final_book_currency_residual_uses_rounding_account(entorno_contable_aislado, direction, rounding_side):
    """A one-cent final book residue balances through the configured account."""
    env = entorno_contable_aislado
    book_id = str(env.book_secondary.id)
    with env.app.app_context():
        book = database.session.get(Book, book_id)
        assert book is not None
        book.currency = "USD"
        rounding = Accounts(
            entity="cacao",
            code=f"RND{uuid4().hex[:6].upper()}",
            name="Ajuste de redondeo",
            classification="expense",
            account_type="rounding",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding)
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = rounding.id
        database.session.flush()
        context = CalculationContext(
            company_id="cacao",
            document_type=f"{direction}_invoice",
            event_type=f"{direction}_invoice_confirmed",
            transaction_direction=direction,
            transaction_date=date(2026, 5, 15),
            posting_date=date(2026, 5, 15),
            party_type="supplier" if direction == "purchase" else "customer",
            party_id="party-test",
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(custom_references={"default_rounding_account_id": rounding.id}),
        )
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=book.id,
            voucher_type=f"{direction}_invoice",
            voucher_id=uuid4().hex[:26],
            document_no="ROUNDING-TEST",
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id="first", debit=Decimal("1")),
                JournalEntryLineProforma(account_id="second", credit=Decimal("1")),
            ]
        )
        debit = direction == "purchase"
        entries = [
            GLEntry(debit=Decimal("1.00") if debit else Decimal("0.99"), credit=Decimal("0.99") if debit else Decimal("1.00")),
        ]
        result = _rounding_entries_if_needed(entries, proforma, context, ledger)
        assert len(result) == 1
        assert result[0].account_id == rounding.id
        assert getattr(result[0], rounding_side) == Decimal("0.01")
        assert result[0].company_currency == "USD"


def test_infinitesimal_source_residual_rounds_at_book_precision(entorno_contable_aislado):
    """A decimal division residue below book precision does not block rounding."""
    env = entorno_contable_aislado
    with env.app.app_context():
        rounding = Accounts(
            entity="cacao",
            code=f"RND{uuid4().hex[:6].upper()}",
            name="Ajuste de redondeo",
            classification="expense",
            account_type="rounding",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding)
        database.session.flush()
        context = CalculationContext(
            company_id="cacao",
            document_type="purchase_receipt",
            event_type="purchase_receipt_confirmed",
            transaction_direction="purchase",
            transaction_date=date(2026, 5, 15),
            posting_date=date(2026, 5, 15),
            party_type="supplier",
            party_id="party-test",
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(custom_references={"default_rounding_account_id": rounding.id}),
        )
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(env.book_secondary.id),
            voucher_type="purchase_receipt",
            voucher_id=uuid4().hex[:26],
            document_no="ROUNDING-EPSILON",
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="NIO",
            company_currency="USD",
            document_base_currency="NIO",
            exchange_rate=Decimal("1") / Decimal("36"),
            document_remarks=None,
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id="debit", debit=Decimal("1")),
                JournalEntryLineProforma(account_id="credit", credit=Decimal("1.00000000000000000000000001")),
            ]
        )
        result = _rounding_entries_if_needed(
            [GLEntry(debit=Decimal("1.00"), credit=Decimal("0.99"))],
            proforma,
            context,
            ledger,
        )
        validate_gl_account_usage(result[0].account_id, ledger.voucher_type)

    assert len(result) == 1
    assert result[0].account_id == rounding.id
    assert result[0].credit == Decimal("0.01")


def test_material_book_imbalance_is_not_hidden_by_rounding(entorno_contable_aislado):
    """A difference larger than the line rounding bound must still fail."""
    env = entorno_contable_aislado
    with env.app.app_context():
        context = CalculationContext(
            company_id="cacao",
            document_type="purchase_invoice",
            event_type="purchase_invoice_confirmed",
            transaction_direction="purchase",
            transaction_date=date(2026, 5, 15),
            posting_date=date(2026, 5, 15),
            party_type="supplier",
            party_id="party-test",
            currency="USD",
            company_currency="USD",
            references=AccountingReferences(custom_references={"default_rounding_account_id": "unused"}),
        )
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(inspect(env.book_primary).identity[0]),
            voucher_type="purchase_invoice",
            voucher_id=uuid4().hex[:26],
            document_no=None,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        entries = [GLEntry(debit=Decimal("1.10"), credit=Decimal("0"))]
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id="debit", debit=Decimal("1")),
                JournalEntryLineProforma(account_id="credit", credit=Decimal("1")),
            ]
        )
        with pytest.raises(PostingError, match="excede el residuo"):
            _rounding_entries_if_needed(entries, proforma, context, ledger)


def test_rounding_account_must_exist_and_belong_to_company(entorno_contable_aislado):
    """A rounding residual cannot create GL evidence against an invalid account."""
    env = entorno_contable_aislado
    with env.app.app_context():
        context = CalculationContext(
            company_id="cacao",
            document_type="purchase_invoice",
            event_type="purchase_invoice_confirmed",
            transaction_direction="purchase",
            transaction_date=date(2026, 5, 15),
            posting_date=date(2026, 5, 15),
            party_type="supplier",
            party_id="party-test",
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(custom_references={"default_rounding_account_id": "missing-account"}),
        )
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(inspect(env.book_primary).identity[0]),
            voucher_type="purchase_invoice",
            voucher_id=uuid4().hex[:26],
            document_no=None,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id="expense", debit=Decimal("1")),
                JournalEntryLineProforma(account_id="payable", credit=Decimal("1")),
            ]
        )
        entries = [GLEntry(debit=Decimal("1.01"), credit=Decimal("1.00"))]

        with pytest.raises(PostingError, match="cuenta contable configurada no existe"):
            _rounding_entries_if_needed(entries, proforma, context, ledger)


def test_quantized_balanced_book_does_not_require_rounding_account(entorno_contable_aislado):
    """Sub-cent source precision that vanishes symmetrically needs no GL adjustment."""
    env = entorno_contable_aislado
    with env.app.app_context():
        context = CalculationContext(
            company_id="cacao",
            document_type="purchase_invoice",
            event_type="purchase_invoice_confirmed",
            transaction_direction="purchase",
            transaction_date=date(2026, 5, 15),
            posting_date=date(2026, 5, 15),
            party_type="supplier",
            party_id="party-test",
            currency="USD",
            company_currency="USD",
            references=AccountingReferences(custom_references={}),
        )
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(inspect(env.book_primary).identity[0]),
            voucher_type="purchase_invoice",
            voucher_id=uuid4().hex[:26],
            document_no=None,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id="expense", debit=Decimal("1.004")),
                JournalEntryLineProforma(account_id="payable", credit=Decimal("1.004")),
            ]
        )
        entries = [
            GLEntry(debit=Decimal("1.00"), credit=Decimal("0")),
            GLEntry(debit=Decimal("0"), credit=Decimal("1.00")),
        ]

        assert _rounding_entries_if_needed(entries, proforma, context, ledger) == []


def test_rounding_account_must_belong_to_company(entorno_contable_aislado):
    """A rounding residual cannot post against another company's account."""
    env = entorno_contable_aislado
    suffix = uuid4().hex[:6].upper()
    with env.app.app_context():
        foreign_entity = Entity(
            code=f"F{suffix}",
            company_name=f"Compañía ajena {suffix}",
            name="Compañía ajena",
            tax_id=f"T{suffix}",
            currency="NIO",
            enabled=True,
            status="activo",
        )
        database.session.add(foreign_entity)
        database.session.flush()
        foreign_account = Accounts(
            entity=foreign_entity.code,
            code=f"FRND{suffix}",
            name="Redondeo ajeno",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(foreign_account)
        database.session.flush()
        context = CalculationContext(
            company_id="cacao",
            document_type="purchase_invoice",
            event_type="purchase_invoice_confirmed",
            transaction_direction="purchase",
            transaction_date=date(2026, 5, 15),
            posting_date=date(2026, 5, 15),
            party_type="supplier",
            party_id="party-test",
            currency="NIO",
            company_currency="NIO",
            references=AccountingReferences(custom_references={"default_rounding_account_id": foreign_account.id}),
        )
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(inspect(env.book_primary).identity[0]),
            voucher_type="purchase_invoice",
            voucher_id=uuid4().hex[:26],
            document_no=None,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        proforma = JournalEntryProforma(
            lines=[
                JournalEntryLineProforma(account_id="expense", debit=Decimal("1")),
                JournalEntryLineProforma(account_id="payable", credit=Decimal("1")),
            ]
        )
        entries = [GLEntry(debit=Decimal("1.01"), credit=Decimal("1.00"))]

        with pytest.raises(PostingError, match="pertenecer a la compañía"):
            _rounding_entries_if_needed(entries, proforma, context, ledger)


def test_legacy_rounding_helper_balances_foreign_book(entorno_contable_aislado):
    """Legacy posting paths receive the same explainable-residual correction."""
    env = entorno_contable_aislado
    with env.app.app_context():
        rounding = Accounts(
            entity="cacao",
            code=f"LRND{uuid4().hex[:6].upper()}",
            name="Redondeo legacy",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = rounding.id
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(inspect(env.book_primary).identity[0]),
            voucher_type="purchase_invoice",
            voucher_id=uuid4().hex[:26],
            document_no=None,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        entries = [
            GLEntry(ledger_id=ledger.ledger_id, debit=Decimal("1.37"), credit=Decimal("0")),
            GLEntry(ledger_id=ledger.ledger_id, debit=Decimal("1.37"), credit=Decimal("0")),
            GLEntry(ledger_id=ledger.ledger_id, debit=Decimal("0"), credit=Decimal("2.73")),
        ]
        result = append_book_rounding_entries(entries, [ledger], SimpleNamespace(company="cacao"))
        assert len(result) == 4
        assert result[-1].account_id == rounding.id
        assert result[-1].credit == Decimal("0.01")
        assert result[-1].company_currency == "USD"


def test_legacy_rounding_helper_rejects_material_difference(entorno_contable_aislado):
    """A material imbalance is not hidden as a rounding residual."""
    env = entorno_contable_aislado
    with env.app.app_context():
        rounding = Accounts(
            entity="cacao",
            code=f"LRND{uuid4().hex[:6].upper()}",
            name="Redondeo legacy",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = rounding.id
        ledger = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(inspect(env.book_primary).identity[0]),
            voucher_type="purchase_invoice",
            voucher_id=uuid4().hex[:26],
            document_no=None,
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="USD",
            company_currency="USD",
            document_base_currency="USD",
            exchange_rate=Decimal("1"),
            document_remarks=None,
        )
        entries = [GLEntry(ledger_id=ledger.ledger_id, debit=Decimal("1.05"), credit=Decimal("1.00"))]
        with pytest.raises(PostingError, match="no balancean por libro"):
            append_book_rounding_entries(entries, [ledger], SimpleNamespace(company="cacao"))
