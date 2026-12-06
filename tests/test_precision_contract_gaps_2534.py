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

from cacao_accounting.contabilidad.posting_service import (
    LedgerContext,
    _cross_currency_bank_debit_note_entries,
)
from cacao_accounting.currency_precision import (
    currency_amount_exceeds,
    currency_amounts_differ,
)
from cacao_accounting.database import Accounts, Book, CompanyDefaultAccount, database


def test_cross_currency_debit_note_absorbs_destination_quantization(
    entorno_contable_aislado,
):
    """La cota incluye la cuantización previa de la moneda de la cuenta."""
    env = entorno_contable_aislado
    with env.app.app_context():
        rounding = Accounts(
            entity="cacao",
            code=f"RND{uuid4().hex[:6].upper()}",
            name="Ajuste de redondeo",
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
        database.session.flush()
        book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
        expense = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
        bank = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        context = LedgerContext(
            company="cacao",
            posting_date=date(2026, 5, 15),
            ledger_id=str(book.id),
            voucher_type="payment_entry",
            voucher_id=uuid4().hex[:26],
            document_no="BANK-DEBIT-CROSS",
            naming_series_id=None,
            accounting_period_id=None,
            fiscal_year_id=None,
            transaction_currency="EUR",
            company_currency="NIO",
            document_base_currency="NIO",
            exchange_rate=Decimal("40"),
            document_remarks=None,
        )
        document = SimpleNamespace(company="cacao", bank_account_id=None)

        entries = _cross_currency_bank_debit_note_entries(
            context=context,
            document=document,
            amount=Decimal("100.00"),
            debit_account_id=expense.id,
            credit_account_id=bank.id,
            destination_currency="USD",
        )

        debit = sum((entry.debit or Decimal("0") for entry in entries), Decimal("0"))
        credit = sum((entry.credit or Decimal("0") for entry in entries), Decimal("0"))
        assert debit == credit == Decimal("4000.04")
        assert entries[-1].account_id == rounding.id
        assert entries[-1].credit == Decimal("0.04")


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


def _rounding_context(env, *, currency: str, exchange_rate: Decimal, destination_currency: str):
    """Construye el contexto y documentos de una nota de débito cross-currency."""
    from uuid import uuid4

    from cacao_accounting.contabilidad.posting_service import LedgerContext
    from cacao_accounting.database import Book, CompanyDefaultAccount

    book = database.session.execute(select(Book).filter_by(entity="cacao", is_primary=True)).scalar_one()
    expense = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    bank = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    context = LedgerContext(
        company="cacao",
        posting_date=date(2026, 5, 15),
        ledger_id=str(book.id),
        voucher_type="payment_entry",
        voucher_id=uuid4().hex[:26],
        document_no="BANK-DEBIT-CROSS",
        naming_series_id=None,
        accounting_period_id=None,
        fiscal_year_id=None,
        transaction_currency=currency,
        company_currency="NIO",
        document_base_currency="NIO",
        exchange_rate=exchange_rate,
        document_remarks=None,
    )
    return context, SimpleNamespace(company="cacao", bank_account_id=None), expense.id, bank.id


def _set_rounding_account(env) -> str:
    from uuid import uuid4

    from cacao_accounting.database import CompanyDefaultAccount

    rounding = Accounts(
        entity="cacao",
        code=f"RND{uuid4().hex[:6].upper()}",
        name="Ajuste de redondeo",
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
    database.session.flush()
    return rounding.id


def test_cross_currency_debit_note_zero_residual_skips_rounding_account(entorno_contable_aislado):
    """Sin residual no se exige cuenta de redondeo ni se agrega línea."""
    env = entorno_contable_aislado
    with env.app.app_context():
        context, document, expense_id, bank_id = _rounding_context(
            env, currency="EUR", exchange_rate=Decimal("40"), destination_currency="NIO"
        )
        entries = _cross_currency_bank_debit_note_entries(
            context=context,
            document=document,
            amount=Decimal("100.00"),
            debit_account_id=expense_id,
            credit_account_id=bank_id,
            destination_currency="NIO",
        )
        assert len(entries) == 2
        assert sum((entry.debit or Decimal("0") for entry in entries), Decimal("0")) == sum(
            (entry.credit or Decimal("0") for entry in entries), Decimal("0")
        )


def test_cross_currency_debit_note_requires_rounding_account(entorno_contable_aislado):
    """Un residual explicable sin cuenta configurada se rechaza atómicamente."""
    from cacao_accounting.contabilidad.posting import PostingError
    from cacao_accounting.database import CompanyDefaultAccount

    env = entorno_contable_aislado
    with env.app.app_context():
        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = None
        database.session.flush()
        context, document, expense_id, bank_id = _rounding_context(
            env, currency="EUR", exchange_rate=Decimal("40"), destination_currency="USD"
        )
        with pytest.raises(PostingError):
            _cross_currency_bank_debit_note_entries(
                context=context,
                document=document,
                amount=Decimal("100.00"),
                debit_account_id=expense_id,
                credit_account_id=bank_id,
                destination_currency="USD",
            )


def test_cross_currency_debit_note_rejects_material_residual(entorno_contable_aislado):
    """Una diferencia mayor a la cota de cuantización no se oculta con redondeo."""
    from types import SimpleNamespace

    from cacao_accounting.contabilidad.posting import PostingError
    from cacao_accounting.contabilidad.posting_service import _append_destination_quantization_rounding

    env = entorno_contable_aislado
    with env.app.app_context():
        _set_rounding_account(env)
        context, document, _expense_id, _bank_id = _rounding_context(
            env, currency="EUR", exchange_rate=Decimal("40"), destination_currency="USD"
        )
        entries = [
            SimpleNamespace(debit=Decimal("100.00"), credit=Decimal("0")),
            SimpleNamespace(debit=Decimal("0"), credit=Decimal("50.00")),
        ]
        with pytest.raises(PostingError):
            _append_destination_quantization_rounding(
                entries,
                context=context,
                document=document,
                destination_quantum=Decimal("0.01"),
                destination_rate=Decimal("1"),
            )


@pytest.mark.parametrize(("currency", "decimals"), [("X0", 0), ("X3", 3), ("X8", 8)])
def test_cross_currency_debit_note_zero_residual_for_other_scales(entorno_contable_aislado, currency, decimals):
    """La rama cross-currency equilibra sin ajuste en escalas 0/3/8."""
    from cacao_accounting.database import Currency, ExchangeRate

    env = entorno_contable_aislado
    with env.app.app_context():
        database.session.add(Currency(code=currency, name=currency, decimals=decimals, active=True, default=False))
        database.session.add(ExchangeRate(origin=currency, destination="NIO", rate=Decimal("40"), date=date(2026, 5, 2)))
        database.session.flush()
        context, document, expense_id, bank_id = _rounding_context(
            env, currency="EUR", exchange_rate=Decimal("40"), destination_currency=currency
        )
        entries = _cross_currency_bank_debit_note_entries(
            context=context,
            document=document,
            amount=Decimal("100.00"),
            debit_account_id=expense_id,
            credit_account_id=bank_id,
            destination_currency=currency,
        )
        assert len(entries) == 2
        assert sum((entry.debit or Decimal("0") for entry in entries), Decimal("0")) == sum(
            (entry.credit or Decimal("0") for entry in entries), Decimal("0")
        )


def test_cross_currency_debit_note_absorbs_negative_residual(entorno_contable_aislado):
    """El signo opuesto del residuo también se corrige en la cuenta configurada."""
    from cacao_accounting.database import Currency, ExchangeRate

    env = entorno_contable_aislado
    with env.app.app_context():
        rounding_id = _set_rounding_account(env)
        database.session.add(Currency(code="USD2", name="Dólar dos", decimals=2, active=True, default=False))
        database.session.add(ExchangeRate(origin="USD2", destination="NIO", rate=Decimal("36.7"), date=date(2026, 5, 2)))
        database.session.flush()
        context, document, expense_id, bank_id = _rounding_context(
            env, currency="EUR", exchange_rate=Decimal("40"), destination_currency="USD2"
        )
        entries = _cross_currency_bank_debit_note_entries(
            context=context,
            document=document,
            amount=Decimal("100.00"),
            debit_account_id=expense_id,
            credit_account_id=bank_id,
            destination_currency="USD2",
        )
        assert len(entries) == 3
        assert entries[-1].account_id == rounding_id
        assert entries[-1].debit == Decimal("0.07")
        assert sum((entry.debit or Decimal("0") for entry in entries), Decimal("0")) == sum(
            (entry.credit or Decimal("0") for entry in entries), Decimal("0")
        )
