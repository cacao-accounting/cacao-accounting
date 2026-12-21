# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2722: retenciones en gastos de caja chica con pasivo fiscal."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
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
    TaxRule,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Fondo NIO con saldo y regla de retención del 10 %."""
    fund_account = Accounts(
        entity="cacao",
        code="PC-WHT-2722",
        name="Caja retenciones",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    withholding_account = Accounts(
        entity="cacao",
        code="WHT-2722",
        name="Retención por pagar",
        account_type="tax",
        classification="liability",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    cost_center = CostCenter(
        entity="cacao",
        code="CCW2722",
        name="Centro retenciones",
        active=True,
        enabled=True,
    )
    database.session.add_all([fund_account, withholding_account, cost_center])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name="Fondo retenciones",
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
            voucher_id="FUND-2722",
        )
    )
    rule = TaxRule(
        company="cacao",
        name="Retención 10%",
        applies_to="purchase",
        concept="withholding_tax",
        tax_type="withholding",
        calculation_method="percentage",
        rate=Decimal("10"),
        account_id=withholding_account.id,
        recognition_event="payment_confirmed",
        is_active=True,
    )
    database.session.add(rule)
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {
        "fund": fund.id,
        "rule": rule.id,
        "withholding_account": withholding_account.id,
        "cost_center": cost_center.code,
        "admin": admin_id,
    }


def test_gasto_con_retencion_separa_base_impuesto_y_efectivo_neto(entorno_contable_aislado):
    """100 de base al 10 %: gasto 100, retención 10 y caja 90."""
    del entorno_contable_aislado
    ids = _escenario()

    expense = create_petty_cash_expense(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Compra con retención",
        amount=Decimal("100"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(posted_date=FECHA, withholding_tax_rule_id=ids["rule"], actor_id=ids["admin"]),
    )

    fund = database.session.get(PettyCashAccount, ids["fund"])
    assert expense.amount == Decimal("100.00000000")
    assert expense.taxable_base == Decimal("100.00000000")
    assert expense.withholding_amount == Decimal("10.00000000")
    assert expense.net_cash_amount == Decimal("90.00000000")
    assert expense.withholding_account_id == ids["withholding_account"]
    entries = database.session.execute(select(GLEntry).where(GLEntry.voucher_id == expense.journal_id)).scalars().all()
    by_account = {entry.account_id: entry for entry in entries}
    expense_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="5201")).scalar_one()
    assert by_account[expense_account.id].debit == Decimal("100.00")
    assert by_account[ids["withholding_account"]].credit == Decimal("10.00")
    assert by_account[fund.account_id].credit == Decimal("90.00")
    assert petty_cash_pending_replenishment_total(fund) == Decimal("90.00000000")


def test_regla_de_retencion_ajena_se_rechaza_sin_gl(entorno_contable_aislado):
    """Una regla inexistente no crea gasto ni asiento."""
    del entorno_contable_aislado
    ids = _escenario()
    gl_before = database.session.execute(select(GLEntry.id)).scalars().all()

    with pytest.raises(ValueError, match="retención"):
        create_petty_cash_expense(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_account_code="5201",
            concept="Compra inválida",
            amount=Decimal("100"),
            cost_center_code=ids["cost_center"],
            details=PettyCashExpenseDetails(posted_date=FECHA, withholding_tax_rule_id="NO-EXISTE"),
        )

    assert database.session.execute(select(GLEntry.id)).scalars().all() == gl_before
