# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Regresiones de brechas de precisión monetaria reportadas en #2534."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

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
