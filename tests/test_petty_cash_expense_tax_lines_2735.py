# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2735: IVA incluido y líneas exentas en gastos de caja chica."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.bancos.services import (
    PettyCashExpenseDetails,
    PettyCashExpenseTaxLineInput,
    create_petty_cash_expense,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    CostCenter,
    GLEntry,
    PettyCashAccount,
    PettyCashExpenseTaxLine,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Fondo NIO, cuenta fiscal y centro de costo."""
    suffix = uuid4().hex[:8]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-TAX-{suffix}",
        name="Caja fiscal",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    tax_account = Accounts(
        entity="cacao",
        code=f"TXI-{suffix}",
        name="IVA acreditable",
        account_type="tax",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    cost_center = CostCenter(entity="cacao", code=f"CT{suffix[:6].upper()}", name="Centro fiscal", active=True, enabled=True)
    database.session.add_all([fund_account, tax_account, cost_center])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Fondo fiscal {suffix}",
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
            voucher_id=f"FUND-{suffix}",
        )
    )
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {
        "fund": fund.id,
        "tax_account": tax_account.id,
        "cost_center": cost_center.code,
        "admin": admin_id,
    }


def test_iva_incluido_se_descompone_en_gasto_e_impuesto(entorno_contable_aislado):
    """115 con IVA 15 % incluido: gasto 100, IVA 15 y caja 115."""
    del entorno_contable_aislado
    ids = _escenario()

    expense = create_petty_cash_expense(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Compra con IVA incluido",
        amount=Decimal("115"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(
            posted_date=FECHA,
            actor_id=ids["admin"],
            tax_lines=(
                PettyCashExpenseTaxLineInput(
                    concept="IVA 15%",
                    base_amount=Decimal("115"),
                    rate=Decimal("15"),
                    account_id=ids["tax_account"],
                    is_included=True,
                ),
            ),
        ),
    )

    fund = database.session.get(PettyCashAccount, ids["fund"])
    entries = (
        database.session.execute(select(GLEntry).where(GLEntry.voucher_id == expense.journal_id))
        .scalars()
        .all()
    )
    by_account = {entry.account_id: entry for entry in entries}
    expense_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    assert by_account[expense_account.id].debit == Decimal("100.00")
    assert by_account[ids["tax_account"]].debit == Decimal("15.00")
    assert by_account[fund.account_id].credit == Decimal("115.00")
    tax_line = database.session.execute(
        select(PettyCashExpenseTaxLine).filter_by(expense_id=expense.id)
    ).scalar_one()
    assert tax_line.base_amount == Decimal("100.00000000")
    assert tax_line.amount == Decimal("15.00000000")


def test_linea_exenta_no_genera_impuesto(entorno_contable_aislado):
    """40 exentos quedan completos en el gasto y no crean débito fiscal."""
    del entorno_contable_aislado
    ids = _escenario()

    expense = create_petty_cash_expense(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Compra exenta",
        amount=Decimal("40"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(
            posted_date=FECHA,
            actor_id=ids["admin"],
            tax_lines=(
                PettyCashExpenseTaxLineInput(
                    concept="Exento",
                    base_amount=Decimal("40"),
                    rate=Decimal("0"),
                    account_id=ids["tax_account"],
                    is_exempt=True,
                ),
            ),
        ),
    )

    entries = (
        database.session.execute(select(GLEntry).where(GLEntry.voucher_id == expense.journal_id))
        .scalars()
        .all()
    )
    assert all(entry.account_id != ids["tax_account"] for entry in entries)
