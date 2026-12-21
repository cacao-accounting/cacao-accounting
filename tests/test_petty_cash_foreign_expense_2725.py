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
from cacao_accounting.database import (
    Accounts,
    Book,
    CostCenter,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    User,
    database,
)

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


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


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


def test_interfaz_registra_gasto_en_moneda_extranjera(entorno_contable_aislado):
    """El formulario expone moneda y tasa y persiste el gasto en USD con equivalente NIO."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()
        admin_id = ids["admin"]

    client = _authenticated_client(app, admin_id)
    response = client.get("/cash_management/petty-cash-expense/new")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'name="transaction_currency"' in html
    assert 'name="exchange_rate"' in html

    response = client.post(
        "/cash_management/petty-cash-expense/new",
        data={
            "company": "cacao",
            "petty_cash_id": ids["fund"],
            "posting_date": FECHA.isoformat(),
            "concept": "Compra en USD desde la interfaz",
            "expense_account_code": "5201",
            "amount": "10",
            "transaction_currency": "USD",
            "exchange_rate": "37",
            "cost_center_code": ids["cost_center"],
        },
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    with app.app_context():
        expense = database.session.execute(select(PettyCashExpense)).scalar_one()
        assert expense.transaction_currency == "USD"
        assert expense.exchange_rate == Decimal("37.000000000")
        assert expense.amount == Decimal("10.00000000")
        assert expense.net_cash_amount == Decimal("370.00000000")
