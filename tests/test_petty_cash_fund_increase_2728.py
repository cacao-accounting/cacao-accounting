# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2728: incremento permanente del fondo mediante el flujo de reposición."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.services import create_petty_cash_replenishment
from cacao_accounting.database import (
    Accounts,
    Book,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReplenishment,
    database,
)

FECHA = date(2026, 5, 15)


def _fondo(cash: Decimal, authorized: Decimal) -> dict[str, str]:
    """Fondo NIO con saldo GL y monto autorizado indicados."""
    suffix = uuid4().hex[:8]
    account = Accounts(
        entity="cacao",
        code=f"PC-2728-{suffix}",
        name="Caja incremento",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(account)
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=account.id,
        name=f"Fondo incremento {suffix}",
        currency="NIO",
        float_amount=authorized,
        is_active=True,
    )
    database.session.add(fund)
    database.session.flush()
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=account.id,
            posting_date=FECHA,
            debit=cash,
            credit=Decimal("0"),
            debit_in_account_currency=cash,
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id=f"OPEN-{suffix}",
        )
    )
    database.session.commit()
    return {"fund": fund.id, "account": account.id}


def _gasto(fund_id: str, amount: Decimal) -> str:
    """Gasto posteado pendiente de reposición."""
    expense = PettyCashExpense(
        company="cacao",
        petty_cash_id=fund_id,
        posting_date=FECHA,
        concept="Gasto de caja chica",
        expense_account_code="5201",
        amount=amount,
        transaction_currency="NIO",
        docstatus=1,
    )
    database.session.add(expense)
    database.session.commit()
    return expense.id


def test_incremento_500_a_800_sin_gastos_genera_reposicion_300(entorno_contable_aislado):
    """El fondo autorizado sube 300 y la reposición cubre exactamente el déficit."""
    del entorno_contable_aislado
    ids = _fondo(cash=Decimal("500"), authorized=Decimal("800"))

    replenishment = create_petty_cash_replenishment(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_ids=[],
        request_date=FECHA,
    )

    assert replenishment.amount == Decimal("300.00000000")
    assert replenishment.status == "borrador"
    assert replenishment.transaction_type == "replenishment"


def test_segunda_solicitud_no_duplica_el_incremento(entorno_contable_aislado):
    """Una reposición vigente ya reserva el incremento y no se repite."""
    del entorno_contable_aislado
    ids = _fondo(cash=Decimal("500"), authorized=Decimal("800"))
    create_petty_cash_replenishment(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_ids=[],
        request_date=FECHA,
    )

    with pytest.raises(ValueError, match="Seleccione al menos un gasto"):
        create_petty_cash_replenishment(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_ids=[],
            request_date=FECHA,
        )
    assert database.session.execute(select(PettyCashReplenishment)).scalars().all() != []


def test_incremento_con_gasto_seleccionado_suma_gasto_y_deficit(entorno_contable_aislado):
    """Con un gasto de 100 el pago cubre el gasto y los 300 de incremento."""
    del entorno_contable_aislado
    ids = _fondo(cash=Decimal("400"), authorized=Decimal("800"))
    expense_id = _gasto(ids["fund"], Decimal("100"))

    replenishment = create_petty_cash_replenishment(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_ids=[expense_id],
        request_date=FECHA,
    )

    assert replenishment.amount == Decimal("400.00000000")


def test_incremento_exige_seleccionar_gastos_pendientes(entorno_contable_aislado):
    """No se incrementa el fondo dejando gastos pendientes que podrían reponerse dos veces."""
    del entorno_contable_aislado
    ids = _fondo(cash=Decimal("400"), authorized=Decimal("800"))
    _gasto(ids["fund"], Decimal("100"))

    with pytest.raises(ValueError, match="Seleccione todos los gastos pendientes"):
        create_petty_cash_replenishment(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_ids=[],
            request_date=FECHA,
        )
