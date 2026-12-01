# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1341: la balanza de query tools incluye el saldo inicial del rango."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.database import Accounts, Book, GLEntry, Modules, database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers.accounting import get_trial_balance


def _context() -> QueryContext:
    return QueryContext(
        user_id="tester",
        company_ids=["cacao"],
        permissions={"accounting.reports.read"},
        is_service_principal=True,
    )


def _add_entry(
    *,
    ledger_id: str,
    account: Accounts,
    posting_date: date,
    debit: str,
    credit: str,
    suffix: str,
) -> None:
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=ledger_id,
            account_id=account.id,
            account_code=account.code,
            account_currency="NIO",
            company_currency="NIO",
            exchange_rate=Decimal("1"),
            posting_date=posting_date,
            debit=Decimal(debit),
            credit=Decimal(credit),
            voucher_type="journal_entry",
            voucher_id=f"TB-QT-1341-{suffix}",
        )
    )


def test_balanza_query_tools_incluye_apertura_y_cierre(entorno_contable_aislado):
    """La cuenta con actividad previa muestra apertura, movimiento y cierre."""
    app = entorno_contable_aislado.app
    with app.app_context():
        if database.session.execute(database.select(Modules.id).filter_by(module="accounting")).scalar_one_or_none() is None:
            database.session.add(Modules(module="accounting", default=False, enabled=True))
        book = database.session.execute(database.select(Book).filter_by(entity="cacao")).scalars().first()
        accounts = database.session.execute(database.select(Accounts).order_by(Accounts.code).limit(2)).scalars().all()
        first_code, second_code = accounts[0].code, accounts[1].code
        _add_entry(ledger_id=book.id, account=accounts[0], posting_date=date(2026, 4, 15), debit="100", credit="0", suffix="A")
        _add_entry(ledger_id=book.id, account=accounts[0], posting_date=date(2026, 5, 10), debit="20", credit="0", suffix="B")
        _add_entry(ledger_id=book.id, account=accounts[1], posting_date=date(2026, 4, 20), debit="0", credit="30", suffix="C")
        database.session.commit()

        result = get_trial_balance.handler(
            context=_context(),
            company_id="cacao",
            ledger_id=book.id,
            date_from="2026-05-01",
            date_to="2026-05-31",
        )

    rows = {item["account_code"]: item for item in result["items"]}
    first = rows[first_code]
    assert Decimal(first["opening_balance"]) == Decimal("100")
    assert Decimal(first["total_debit"]) == Decimal("20")
    assert Decimal(first["total_credit"]) == Decimal("0")
    assert Decimal(first["ending_balance"]) == Decimal("120")
    assert Decimal(first["balance"]) == Decimal("120")

    second = rows[second_code]
    assert Decimal(second["opening_balance"]) == Decimal("-30")
    assert Decimal(second["total_debit"]) == Decimal("0")
    assert Decimal(second["total_credit"]) == Decimal("0")
    assert Decimal(second["ending_balance"]) == Decimal("-30")


def test_balanza_query_tools_excluye_actividad_posterior(entorno_contable_aislado):
    """Los asientos posteriores al corte no alteran la balanza consultada."""
    app = entorno_contable_aislado.app
    with app.app_context():
        book = database.session.execute(database.select(Book).filter_by(entity="cacao")).scalars().first()
        account = database.session.execute(database.select(Accounts).order_by(Accounts.code)).scalars().first()
        account_code = account.code
        _add_entry(ledger_id=book.id, account=account, posting_date=date(2026, 6, 10), debit="50", credit="0", suffix="D")
        database.session.commit()

        result = get_trial_balance.handler(
            context=_context(),
            company_id="cacao",
            ledger_id=book.id,
            date_from="2026-05-01",
            date_to="2026-05-31",
        )

    assert all(item["account_code"] != account_code for item in result["items"])
