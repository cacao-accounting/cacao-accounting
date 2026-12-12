# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones de brechas de precisión monetaria reportadas en #2534."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.currency_precision import (
    currency_amount_exceeds,
    currency_amounts_differ,
)
from cacao_accounting.database import Accounts, database


def test_currency_amount_comparison_respects_configured_scale(entorno_contable_aislado):
    """La tolerancia no puede aceptar un quantum extra en monedas de 3 decimales."""
    from cacao_accounting.database import Currency

    with entorno_contable_aislado.app.app_context():
        database.session.add(Currency(code="KWD", name="Dinar", decimals=3, active=True, default=False))
        database.session.flush()
        assert currency_amount_exceeds(Decimal("10.001"), Decimal("10.000"), "KWD")
        assert not currency_amount_exceeds(Decimal("10.0004"), Decimal("10.000"), "KWD")
        assert currency_amounts_differ(Decimal("10.001"), Decimal("10.000"), "KWD")
        assert not currency_amounts_differ(Decimal("10.004"), Decimal("10.00"), "NIO")


def test_currency_amount_comparison_fails_closed_without_precision(entorno_contable_aislado):
    """Una moneda sin escala configurada no se compara con Decimales crudos."""
    from cacao_accounting.currency_precision import CurrencyPrecisionError

    with entorno_contable_aislado.app.app_context():
        with pytest.raises(CurrencyPrecisionError):
            currency_amount_exceeds(Decimal("1"), Decimal("1"), "UNCONFIGURED")
        with pytest.raises(CurrencyPrecisionError):
            currency_amounts_differ(Decimal("1"), Decimal("1"), None)


def test_reconciliation_allocation_reports_currency_precision_configuration(entorno_contable_aislado):
    """La importación de conciliaciones informa la moneda mal configurada, no un exceso."""
    from cacao_accounting.api.line_import import _validate_payment_reconciliation_amounts

    with entorno_contable_aislado.app.app_context():
        reference = SimpleNamespace(
            id="DOC-2534",
            company="cacao",
            document_type="purchase_invoice",
            transaction_currency="UNCONFIGURED",
            posting_date=date(2026, 5, 15),
            grand_total=Decimal("100.00"),
        )
        payment = SimpleNamespace(
            id="PAY-2534",
            docstatus=1,
            paid_amount=Decimal("100.00"),
            received_amount=Decimal("0"),
            currency="NIO",
        )
        errors: list[dict[str, object]] = []
        _validate_payment_reconciliation_amounts(
            {"allocated_amount": "10.00"},
            payment,
            reference,
            Decimal("1"),
            1,
            errors,
        )
        assert len(errors) == 1
        assert errors[0]["field"] == "allocated_amount"
        assert "UNCONFIGURED" in str(errors[0]["message"])
        assert "excede" not in str(errors[0]["message"])


def test_budget_import_reports_currency_precision_configuration(entorno_contable_aislado):
    """El consumidor de presupuesto devuelve un mensaje traducido y accionable."""
    from cacao_accounting.contabilidad.budget_import_service import BudgetImportService

    with entorno_contable_aislado.app.app_context():
        message = BudgetImportService()._validate_total_value("10", Decimal("10"), "UNCONFIGURED")

    assert message is not None
    assert "precisión decimal configurada" in message


def test_post_payment_entry_rejects_foreign_rounding_account(entorno_contable_aislado):
    """El posting cross-currency valida la compañía de la cuenta de redondeo."""
    from cacao_accounting.approval_engine import approved_execution
    from cacao_accounting.contabilidad.posting import PostingError
    from cacao_accounting.contabilidad.posting_service import post_payment_entry
    from cacao_accounting.database import (
        CompanyDefaultAccount,
        Currency,
        Entity,
        ExchangeRate,
        PaymentEntry,
        User,
    )
    from cacao_accounting.internal_control_service import audit_actor

    env = entorno_contable_aislado
    with env.app.app_context():
        for code in ("EUR", "USD"):
            existing = database.session.execute(select(Currency).filter_by(code=code)).scalar_one_or_none()
            if existing is None:
                database.session.add(Currency(code=code, name=code, decimals=2, active=True, default=False))
        database.session.flush()
        for origin, rate in (("EUR", Decimal("40")), ("USD", Decimal("36.7"))):
            database.session.add(ExchangeRate(origin=origin, destination="NIO", rate=rate, date=date(2026, 5, 2)))
        database.session.flush()
        foreign_entity = Entity(
            code="OTRA",
            company_name="Otra Compañía",
            tax_id="OTRA-2534-POST",
            currency="NIO",
        )
        database.session.add(foreign_entity)
        database.session.flush()
        foreign_account = Accounts(
            entity="OTRA",
            code="RND-OTRA-POST",
            name="Redondeo ajeno",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(foreign_account)
        expense = Accounts(
            entity="cacao",
            code=f"EXP-USD-{uuid4().hex[:6].upper()}",
            name="Gasto en dólares",
            classification="expense",
            account_type="expense",
            active=True,
            enabled=True,
            group=False,
            currency="USD",
        )
        database.session.add(expense)
        database.session.flush()
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = foreign_account.id
        bank = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        payment = PaymentEntry(
            company="cacao",
            payment_type="debit_note",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            paid_amount=Decimal("100.00"),
            received_amount=Decimal("100.00"),
            currency="EUR",
            transaction_currency="EUR",
            base_currency="NIO",
            exchange_rate=Decimal("40"),
            paid_from_account_id=bank.id,
            paid_to_account_id=expense.id,
            document_no=f"DN-{uuid4().hex[:8]}",
        )
        database.session.add(payment)
        database.session.flush()
        actor_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

        with audit_actor(actor_id, "Admin"), approved_execution(payment, actor_id):
            with pytest.raises(PostingError, match="compañía"):
                post_payment_entry(payment)


def test_settlement_multireference_uses_independent_oracle(entorno_contable_aislado):
    """El settlement multirreferencia conserva conversiones fraccionarias a escala 8."""
    from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP

    from cacao_accounting.accounting_engine.document_builders import (
        _payment_build_spec,
        _payment_settlement_amounts,
    )
    from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine, SettlementOptions
    from cacao_accounting.database import (
        Currency,
        DocumentRelation,
        PaymentEntry,
        PaymentReference,
        Party,
        PurchaseInvoice,
    )
    from cacao_accounting.numbers import quantize_money

    document_rate = Decimal("0.027304277")
    settlement_rate = Decimal("36.789123458")
    invoice_rows = (
        (Decimal("7000.12345678"), Decimal("5000.12345678")),
        (Decimal("8000.00000000"), Decimal("6619.88654323")),
    )

    with entorno_contable_aislado.app.app_context():
        for code in ("DOC8", "PAY8"):
            existing = database.session.execute(select(Currency).filter_by(code=code)).scalar_one_or_none()
            if existing is None:
                database.session.add(Currency(code=code, name=code, decimals=8, active=True, default=False))
        database.session.flush()
        supplier = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
        invoices = []
        references = []
        payment = PaymentEntry(
            company="cacao",
            payment_type="pay",
            party_type="supplier",
            party_id=supplier.id,
            posting_date=date(2026, 5, 15),
            docstatus=1,
            paid_amount=Decimal("1000.00000000"),
            received_amount=Decimal("1000.00000000"),
            base_paid_amount=Decimal("1000.00000000") * settlement_rate,
            base_received_amount=Decimal("1000.00000000") * settlement_rate,
            currency="PAY8",
            transaction_currency="PAY8",
            base_currency="NIO",
            exchange_rate=settlement_rate,
            document_no=f"PAY-MULTI-{uuid4().hex[:8]}",
        )
        database.session.add(payment)
        database.session.flush()
        for index, (outstanding, allocated) in enumerate(invoice_rows, start=1):
            invoice = PurchaseInvoice(
                company="cacao",
                document_type="purchase_invoice",
                document_no=f"PI-MULTI-{index}",
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                posting_date=date(2026, 5, 15),
                docstatus=1,
                transaction_currency="DOC8",
                base_currency="NIO",
                exchange_rate=document_rate,
                grand_total=outstanding,
                outstanding_amount=outstanding,
            )
            database.session.add(invoice)
            database.session.flush()
            invoices.append(invoice)
            reference = PaymentReference(
                payment_id=payment.id,
                reference_type="purchase_invoice",
                reference_id=invoice.id,
                allocated_amount=allocated,
                total_amount=outstanding,
                outstanding_amount=outstanding,
                payment_amount=allocated,
                party_type="supplier",
                party_id=supplier.id,
                company="cacao",
                currency="DOC8",
                payment_currency="PAY8",
                exchange_rate=document_rate,
                payment_exchange_rate=settlement_rate,
            )
            database.session.add(reference)
            database.session.flush()
            references.append(reference)
            database.session.add(
                DocumentRelation(
                    source_type="purchase_invoice",
                    source_id=str(invoice.id),
                    target_type="payment_entry",
                    target_id=str(payment.id),
                    target_item_id=str(reference.id),
                    company="cacao",
                    qty=allocated,
                    qty_in_base_uom=allocated,
                    uom="UND",
                    rate=document_rate.quantize(Decimal("0.00000001")),
                    amount=allocated,
                    relation_type="payment_allocation",
                    status="active",
                )
            )
        database.session.flush()

        spec = _payment_build_spec(payment)
        assert spec is not None
        amounts = _payment_settlement_amounts(
            document=payment,
            spec=spec,
            settlement_references=references,
            has_any_reference=True,
            company="cacao",
        )

        independent_total = sum((invoice.outstanding_amount for invoice in invoices), Decimal("0"))
        independent_settlement = sum((reference.allocated_amount for reference in references), Decimal("0"))
        assert amounts.document_total == independent_total == Decimal("15000.12345678")
        assert amounts.settlement_amount == independent_settlement == Decimal("11620.01000001")
        assert amounts.document_exchange_rate == document_rate
        assert amounts.settlement_exchange_rate == settlement_rate
        assert amounts.company_open_balance == independent_total * document_rate

        result = SettlementEngine().calculate(
            document_total=amounts.document_total,
            open_balance=amounts.company_open_balance,
            settlement_amount=amounts.settlement_amount,
            withholding_rules=[],
            options=SettlementOptions(
                transaction_direction="purchase",
                document_currency="DOC8",
                company_currency="NIO",
                settlement_currency="PAY8",
                document_exchange_rate=amounts.document_exchange_rate,
                settlement_exchange_rate=amounts.settlement_exchange_rate,
            ),
        )

        quantum = Decimal("0.00000001")
        exact_cash = amounts.settlement_amount * amounts.document_exchange_rate / amounts.settlement_exchange_rate
        direct_scale_8 = quantize_money(exact_cash, 8)
        via_nine_decimals = quantize_money(exact_cash.quantize(Decimal("0.000000001"), rounding=ROUND_HALF_EVEN), 8)
        assert direct_scale_8 != via_nine_decimals
        assert result.errors == []
        assert result.cash_amount == exact_cash
        assert quantize_money(result.cash_amount, 8) == direct_scale_8

        proportion = amounts.settlement_amount / amounts.document_total
        carried = (amounts.company_open_balance * proportion).quantize(quantum, rounding=ROUND_HALF_UP)
        remaining = amounts.company_open_balance - carried
        settlement_company = (exact_cash * amounts.settlement_exchange_rate).quantize(quantum, rounding=ROUND_HALF_UP)
        revalued = ((amounts.document_total - amounts.settlement_amount) * amounts.document_exchange_rate).quantize(
            quantum, rounding=ROUND_HALF_UP
        )
        assert result.remaining_balance == remaining
        assert result.exchange_difference == carried - settlement_company
        assert result.unrealized_exchange_difference == remaining - revalued


def test_settlement_preserves_intermediate_precision_for_eight_decimals():
    """El settlement no descarta precisión antes de la cuantización final."""
    from cacao_accounting.accounting_engine.settlement.engine import SettlementEngine, SettlementOptions

    document_rate = Decimal("36.7")
    settlement_rate = Decimal("36.71")
    settlement_amount = Decimal("33.33333333")
    document_total = Decimal("100.00000000")
    open_balance = Decimal("100.00000000")
    result = SettlementEngine().calculate(
        document_total=document_total,
        open_balance=open_balance,
        settlement_amount=settlement_amount,
        withholding_rules=[],
        options=SettlementOptions(
            transaction_direction="sales",
            document_currency="X8",
            company_currency="NIO",
            settlement_currency="USD8",
            document_exchange_rate=document_rate,
            settlement_exchange_rate=settlement_rate,
        ),
    )

    expected_cash = settlement_amount * document_rate / settlement_rate
    assert result.errors == []
    assert result.cash_amount == expected_cash
    assert result.cash_amount * settlement_rate == settlement_amount * document_rate

    quantum = Decimal("0.00000001")
    proportion = settlement_amount / document_total
    carried = (open_balance * proportion).quantize(quantum, rounding="ROUND_HALF_UP")
    settlement_company = (expected_cash * settlement_rate).quantize(quantum, rounding="ROUND_HALF_UP")
    remaining = open_balance - carried
    assert result.remaining_balance == remaining
    assert result.exchange_difference == settlement_company - carried
    revalued = ((document_total - settlement_amount) * document_rate).quantize(quantum, rounding="ROUND_HALF_UP")
    assert result.unrealized_exchange_difference == revalued - remaining
