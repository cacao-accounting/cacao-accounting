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
    PettyCashExpenseDetails,
    PettyCashExpenseLine,
    create_petty_cash_expense,
    get_petty_cash_rendition_draft,
    post_petty_cash_expense_journal,
    save_petty_cash_rendition_draft,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    ComprobanteContableDetalle,
    CostCenter,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashVoucher,
    User,
    database,
)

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


def _vale(fund_id: str, amount: Decimal = Decimal("200")) -> str:
    """Vale entregado al custodio del escenario."""
    voucher = PettyCashVoucher(
        company="cacao",
        petty_cash_id=fund_id,
        posting_date=FECHA,
        delivered_to="Ana QA",
        concept="Rendición CC-045",
        amount=amount,
        transaction_currency="NIO",
        voucher_status="entregado",
        docstatus=1,
    )
    database.session.add(voucher)
    database.session.commit()
    return str(voucher.id)


def test_rendicion_liquida_el_vale_una_sola_vez(entorno_contable_aislado):
    """70 + 100 de un vale de 200: un gasto de 170 y remanente 30 trazable."""
    del entorno_contable_aislado
    ids = _escenario()
    voucher_id = _vale(ids["fund"])

    expense = create_petty_cash_expense(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_account_code="5201",
        concept="Rendición CC-045",
        amount=Decimal("170"),
        cost_center_code=ids["cost_center"],
        details=PettyCashExpenseDetails(
            beneficiary="Ana QA",
            posted_date=FECHA,
            voucher_id=voucher_id,
            actor_id=ids["admin"],
            expense_lines=(
                PettyCashExpenseLine("5201", Decimal("70"), ids["cost_center"], "Comprobante A"),
                PettyCashExpenseLine(ids["second_expense"], Decimal("100"), ids["cost_center"], "Comprobante B"),
            ),
            remainder_confirmed_by=ids["admin"],
            remainder_confirmed_at=FECHA,
        ),
    )

    voucher = database.session.get(PettyCashVoucher, voucher_id)
    assert expense.docstatus == 1
    assert expense.amount == Decimal("170.00000000")
    assert voucher is not None and voucher.voucher_status == "liquidado"
    assert voucher.expense_id == expense.id
    assert "30.00" in (expense.remarks or "")
    details = (
        database.session.execute(
            select(ComprobanteContableDetalle).where(ComprobanteContableDetalle.transaction_id == expense.journal_id)
        )
        .scalars()
        .all()
    )
    assert len(details) == 3
    assert sum((detail.value for detail in details), Decimal("0")) == Decimal("0")

    with pytest.raises(ValueError, match="no esta disponible"):
        create_petty_cash_expense(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_account_code="5201",
            concept="Segunda rendición",
            amount=Decimal("170"),
            cost_center_code=ids["cost_center"],
            details=PettyCashExpenseDetails(
                beneficiary="Ana QA",
                posted_date=FECHA,
                voucher_id=voucher_id,
                actor_id=ids["admin"],
                expense_lines=(PettyCashExpenseLine("5201", Decimal("170"), ids["cost_center"]),),
                remainder_confirmed_by=ids["admin"],
            ),
        )


def test_rendicion_sin_confirmar_remanente_no_tiene_efectos(entorno_contable_aislado):
    """El vale sigue entregado y no se crea gasto si el remanente no se confirma."""
    del entorno_contable_aislado
    ids = _escenario()
    voucher_id = _vale(ids["fund"])
    expenses_before = database.session.execute(select(PettyCashExpense.id)).scalars().all()

    with pytest.raises(ValueError, match="remanente"):
        create_petty_cash_expense(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_account_code="5201",
            concept="Rendición incompleta",
            amount=Decimal("170"),
            cost_center_code=ids["cost_center"],
            details=PettyCashExpenseDetails(
                beneficiary="Ana QA",
                posted_date=FECHA,
                voucher_id=voucher_id,
                actor_id=ids["admin"],
                expense_lines=(
                    PettyCashExpenseLine("5201", Decimal("70"), ids["cost_center"]),
                    PettyCashExpenseLine(ids["second_expense"], Decimal("100"), ids["cost_center"]),
                ),
            ),
        )

    voucher = database.session.get(PettyCashVoucher, voucher_id)
    assert voucher is not None and voucher.voucher_status == "entregado"
    assert voucher.expense_id is None
    assert database.session.execute(select(PettyCashExpense.id)).scalars().all() == expenses_before


def test_borrador_de_rendicion_se_reabre_y_actualiza_sin_liquidar(entorno_contable_aislado):
    """Guardar dos veces mantiene una sola rendición borrador y el vale entregado."""
    del entorno_contable_aislado
    ids = _escenario()
    voucher_id = _vale(ids["fund"])

    first = save_petty_cash_rendition_draft(
        voucher_id=voucher_id,
        lines=(
            PettyCashExpenseLine("5201", Decimal("70"), ids["cost_center"], "Comprobante A"),
            PettyCashExpenseLine(ids["second_expense"], Decimal("100"), ids["cost_center"], "Comprobante B"),
        ),
        actor_id=ids["admin"],
    )

    voucher = database.session.get(PettyCashVoucher, voucher_id)
    assert voucher is not None and voucher.voucher_status == "entregado"
    assert voucher.expense_id is None
    assert get_petty_cash_rendition_draft(voucher_id) == first

    second = save_petty_cash_rendition_draft(
        voucher_id=voucher_id,
        lines=(
            PettyCashExpenseLine("5201", Decimal("70"), ids["cost_center"], "Comprobante A"),
            PettyCashExpenseLine(ids["second_expense"], Decimal("120"), ids["cost_center"], "Comprobante B corregido"),
        ),
        remainder_confirmed_by=ids["admin"],
        remainder_confirmed_at=FECHA,
        actor_id=ids["admin"],
    )

    assert second.expense_id == first.expense_id
    assert [line.amount for line in second.lines] == [Decimal("70"), Decimal("120")]
    assert second.remainder_confirmed_by == ids["admin"]
    drafts = (
        database.session.execute(select(PettyCashExpense).where(PettyCashExpense.voucher_id == voucher_id)).scalars().all()
    )
    assert len(drafts) == 1 and drafts[0].docstatus == 0
    assert database.session.execute(select(GLEntry).where(GLEntry.voucher_id == drafts[0].id)).scalars().all() == []
