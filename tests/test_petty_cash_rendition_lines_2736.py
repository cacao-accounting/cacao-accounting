# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2736: una rendición consolida varias líneas de gasto en un solo asiento."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.services import (
    PettyCashExpenseLine,
    post_petty_cash_expense_journal,
)
from cacao_accounting.database import Accounts, ComprobanteContableDetalle, CostCenter, PettyCashAccount, User, database

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Fondo NIO, segunda cuenta de gasto y centro de costo."""
    suffix = uuid4().hex[:8]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-R-{suffix}",
        name="Caja rendición",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    second_expense = Accounts(
        entity="cacao",
        code=f"GX-R-{suffix}",
        name="Segundo gasto",
        account_type="expense",
        classification="expense",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    cost_center = CostCenter(
        entity="cacao",
        code=f"CC{suffix[:6].upper()}",
        name="Centro rendición",
        active=True,
        enabled=True,
    )
    database.session.add_all([fund_account, second_expense, cost_center])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Fondo rendición {suffix}",
        currency="NIO",
        float_amount=Decimal("500"),
        is_active=True,
    )
    database.session.add(fund)
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {
        "fund": fund.id,
        "second_expense": second_expense.code,
        "cost_center": cost_center.code,
        "admin": admin_id,
    }


def test_rendicion_con_dos_lineas_genera_un_solo_asiento(entorno_contable_aislado):
    """Dos débitos de gasto y un crédito al fondo, balanceados por 170."""
    del entorno_contable_aislado
    ids = _escenario()
    fund = database.session.get(PettyCashAccount, ids["fund"])

    journal = post_petty_cash_expense_journal(
        company="cacao",
        petty_cash=fund,
        expense_account_code="5201",
        concept="Rendición CC-045",
        amount=Decimal("170"),
        cost_center_code=ids["cost_center"],
        posted_date=FECHA,
        actor_id=ids["admin"],
        commit=False,
        expense_lines=[
            PettyCashExpenseLine("5201", Decimal("70"), ids["cost_center"], "Comprobante A"),
            PettyCashExpenseLine(ids["second_expense"], Decimal("100"), ids["cost_center"], "Comprobante B"),
        ],
    )

    details = (
        database.session.execute(
            select(ComprobanteContableDetalle)
            .where(ComprobanteContableDetalle.transaction_id == journal.id)
            .order_by(ComprobanteContableDetalle.order)
        )
        .scalars()
        .all()
    )
    fund_gl_code = database.session.get(Accounts, fund.account_id).code
    assert len(details) == 3
    assert sum((detail.value for detail in details), Decimal("0")) == Decimal("0")
    assert sum((detail.value for detail in details if detail.value > 0), Decimal("0")) == Decimal("170")
    assert details[-1].account == fund_gl_code and details[-1].value == Decimal("-170")
    database.session.rollback()


def test_rendicion_rechaza_total_distinto(entorno_contable_aislado):
    """El total de las líneas debe coincidir con el importe de la rendición."""
    del entorno_contable_aislado
    ids = _escenario()
    fund = database.session.get(PettyCashAccount, ids["fund"])

    with pytest.raises(ValueError, match="total de la rendición"):
        post_petty_cash_expense_journal(
            company="cacao",
            petty_cash=fund,
            expense_account_code="5201",
            concept="Rendición inválida",
            amount=Decimal("170"),
            cost_center_code=ids["cost_center"],
            posted_date=FECHA,
            actor_id=ids["admin"],
            commit=False,
            expense_lines=[PettyCashExpenseLine("5201", Decimal("70"), ids["cost_center"])],
        )
