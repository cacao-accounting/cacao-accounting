# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1089/#1264: no se cambia la cuenta GL de una caja chica con historial."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.bancos.services import update_petty_cash_account
from cacao_accounting.database import (
    Accounts,
    Book,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReplenishment,
    PettyCashVoucher,
    database,
)


def _cuentas() -> tuple[Accounts, Accounts]:
    suffix = uuid4().hex[:8]
    first = Accounts(
        entity="cacao",
        code=f"PC-A-{suffix}",
        name="Caja chica A",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    second = Accounts(
        entity="cacao",
        code=f"PC-B-{suffix}",
        name="Caja chica B",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([first, second])
    database.session.flush()
    return first, second


def _fondo(account_id: str) -> PettyCashAccount:
    fund = PettyCashAccount(
        company="cacao",
        account_id=account_id,
        name=f"Caja {uuid4().hex[:8]}",
        currency="NIO",
        float_amount=Decimal("100"),
        is_default=False,
        is_active=True,
    )
    database.session.add(fund)
    database.session.flush()
    return fund


def test_no_cambia_cuenta_con_movimientos_gl(entorno_contable_aislado):
    """Un débito histórico en la cuenta anterior bloquea el cambio de cuenta."""
    app = entorno_contable_aislado.app
    with app.app_context():
        first, second = _cuentas()
        fund = _fondo(first.id)
        book = database.session.execute(
            database.select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))
        ).scalar_one()
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=book.id,
                account_id=first.id,
                debit=Decimal("100"),
                credit=Decimal("0"),
                is_cancelled=False,
                is_reversal=False,
                posting_date=date(2026, 5, 15),
                voucher_type="petty_cash_replenishment",
                voucher_id="FUND-1264",
            )
        )
        database.session.commit()

        with pytest.raises(ValueError, match="movimientos registrados"):
            update_petty_cash_account(fund, account_id=second.id)

        database.session.refresh(fund)
        assert fund.account_id == first.id


def test_no_cambia_cuenta_con_gasto_vale_o_reposicion(entorno_contable_aislado):
    """Cada documento operativo histórico bloquea el cambio aunque el GL esté en cero."""
    app = entorno_contable_aislado.app
    with app.app_context():
        first, second = _cuentas()
        cases = [
            PettyCashExpense(
                company="cacao",
                concept="Gasto histórico",
                expense_account_code="5201",
                amount=Decimal("10"),
                posting_date=date(2026, 5, 15),
                docstatus=1,
            ),
            PettyCashVoucher(
                company="cacao",
                concept="Vale histórico",
                amount=Decimal("10"),
                posting_date=date(2026, 5, 15),
                docstatus=1,
                voucher_status="entregado",
            ),
            PettyCashReplenishment(
                company="cacao",
                request_date=date(2026, 5, 15),
                amount=Decimal("10"),
                status="aprobado",
                docstatus=1,
            ),
        ]
        for record in cases:
            fund = _fondo(first.id)
            fund_id = fund.id
            record.petty_cash_id = fund.id
            database.session.add(record)
            database.session.commit()

            with pytest.raises(ValueError, match="movimientos registrados"):
                update_petty_cash_account(fund, account_id=second.id)

            database.session.rollback()
            persisted_fund = database.session.get(PettyCashAccount, fund_id)
            assert persisted_fund is not None
            assert persisted_fund.account_id == first.id


def test_permite_cambiar_cuenta_sin_historial(entorno_contable_aislado):
    """Un fondo recién creado puede corregir su cuenta contable."""
    app = entorno_contable_aislado.app
    with app.app_context():
        first, second = _cuentas()
        fund = _fondo(first.id)
        database.session.commit()

        actualizado = update_petty_cash_account(fund, account_id=second.id)

        assert actualizado.account_id == second.id
