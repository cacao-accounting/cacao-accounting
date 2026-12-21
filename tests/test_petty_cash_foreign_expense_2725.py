# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2725: gastos de caja chica en moneda distinta a la del fondo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.bancos.services import (
    PettyCashExpenseDetails,
    create_petty_cash_expense,
    petty_cash_pending_replenishment_total,
)
from cacao_accounting.database import Accounts, Book, CostCenter, GLEntry, PettyCashAccount, User, database

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Fondo NIO con saldo y un centro de costo."""
    fund_account = Accounts(
        entity="cacao",
        code="PC-FX-2725",
        name="Caja multimoneda",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    cost_center = CostCenter(entity="cacao", code="CCFX2725", name="Centro FX", active=True, enabled=True)
    database.session.add_all([fund_account, cost_center])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name="Fondo multimoneda",
        currency="NIO",
        float_amount=Decimal("1000"),
        is_active=True,
    )
    database.session.add(fund)
    database.session.flush()
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=fund_account.id,
            posting_date=FECHA,
            debit=Decimal("1000"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("1000"),
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id="FUND-2725",
        )
    )
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {"fund": fund.id, "cost_center": cost_center.code, "fund_account": fund_account.id, "admin": admin_id}


def test_gasto_en_usd_conserva_tasa_y_equivalente_en_fondo(entorno_contable_aislado):
    """10 USD a 37 afectan el fondo por 370 NIO y el asiento queda balanceado."""
    del entorno_contable_aislado
    ids = _escenario()

    expense = create_petty_cash_expense(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Compra en USD",
        amount=Decimal("10"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(
            posted_date=FECHA,
            transaction_currency="USD",
            exchange_rate=Decimal("37"),
            actor_id=ids["admin"],
        ),
    )

    fund = database.session.get(PettyCashAccount, ids["fund"])
    assert fund is not None
    assert expense.amount == Decimal("10.00000000")
    assert expense.transaction_currency == "USD"
    assert expense.exchange_rate == Decimal("37.000000000")
    assert expense.net_cash_amount == Decimal("370.00000000")
    entries = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == expense.journal_id)).scalars().all()
    expense_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    by_account = {entry.account_id: entry for entry in entries}
    assert by_account[expense_account.id].debit == Decimal("370.00")
    assert by_account[fund.account_id].credit == Decimal("370.00")
    assert petty_cash_pending_replenishment_total(fund) == Decimal("370.00000000")
