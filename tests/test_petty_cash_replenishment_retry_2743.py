# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2743: una reposición rechazada por el banco se reintenta sin duplicar."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask_login import login_user

from cacao_accounting.bancos.services import petty_cash_ledger_balance, replenish_petty_cash
from cacao_accounting.contabilidad.posting_service import cancel_document
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    Book,
    ExchangeRate,
    GLEntry,
    PaymentEntry,
    PettyCashAccount,
    PettyCashReplenishment,
    User,
    database,
)

FECHA = date(2026, 5, 15)


@pytest.fixture(params=["sqlite", "postgresql"])
def entorno_contable(request: pytest.FixtureRequest):
    """Ejecuta el caso en SQLite y, si hay motor real, en PostgreSQL."""
    if request.param == "postgresql":
        return request.getfixturevalue("entorno_contable_postgresql")
    return request.getfixturevalue("entorno_contable_aislado")


def _escenario() -> dict[str, str]:
    """Fondo y banco en NIO con una reposición aprobada de 100."""
    suffix = uuid4().hex[:8]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-2743-{suffix}",
        name="Caja reintento",
        classification="asset",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    bank_gl = Accounts(
        entity="cacao",
        code=f"BK-2743-{suffix}",
        name="Banco reintento",
        classification="asset",
        account_type="bank",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([fund_account, bank_gl])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Caja reintento {suffix}",
        currency="NIO",
        float_amount=Decimal("500"),
        is_default=False,
        is_active=True,
    )
    bank = Bank(name=f"Banco reintento {suffix}")
    database.session.add_all([fund, bank])
    database.session.flush()
    bank_account = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta NIO {suffix}",
        account_no=f"NIO-{suffix}",
        currency="NIO",
        is_active=True,
        gl_account_id=bank_gl.id,
    )
    database.session.add(bank_account)
    database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("37"), date=FECHA))
    replenishment = PettyCashReplenishment(
        company="cacao",
        petty_cash_id=fund.id,
        request_date=FECHA,
        amount=Decimal("100"),
        status="aprobado",
        docstatus=1,
    )
    database.session.add(replenishment)
    database.session.flush()
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    database.session.commit()
    return {
        "fund": fund.id,
        "bank": bank_account.id,
        "replenishment": replenishment.id,
        "admin": str(admin.id),
        "fund_account": fund_account.id,
        "bank_account": bank_gl.id,
    }


def _saldo_por_cuenta(account_id: str, ledger_id: str) -> Decimal:
    """Saldo deudor del GL de una cuenta en un libro, sumando débitos y créditos."""
    entries = (
        database.session.execute(database.select(GLEntry).filter_by(account_id=account_id, ledger_id=ledger_id))
        .scalars()
        .all()
    )
    return sum((entry.debit - entry.credit for entry in entries), Decimal("0"))


def test_rechazo_bancario_reintenta_con_una_sola_salida_neta(entorno_contable):
    """Anular la nota rechazada reabre la reposición y el reintento no duplica.

    Ejercita los guards de inmutabilidad como en Cloud: la anulación debe
    revertir el desembolso sin reescribir evidencia y el reintento debe dejar
    una sola salida neta.
    """
    app = entorno_contable.app
    with app.app_context():
        ids = _escenario()
        admin = database.session.get(User, ids["admin"])
        # Los guards de producción evalúan la transición al vaciar la sesión.
        app.config["INTERNAL_CONTROLS_ENFORCE"] = True

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            first = replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])
            first_payment = database.session.get(PaymentEntry, first.bank_debit_note_id)
            fund = database.session.get(PettyCashAccount, ids["fund"])
            assert petty_cash_ledger_balance(fund) == Decimal("100")

            cancel_document(
                first_payment,
                reason="Rechazo bancario",
                actor_user_id=ids["admin"],
                cancellation_date=FECHA,
            )
            database.session.commit()
            reopened = database.session.get(PettyCashReplenishment, ids["replenishment"])
            assert reopened.status == "aprobado"
            assert reopened.bank_debit_note_id is None
            assert reopened.bank_account_id is None
            assert petty_cash_ledger_balance(database.session.get(PettyCashAccount, ids["fund"])) == Decimal("0")

            second = replenish_petty_cash(reopened, bank_account_id=ids["bank"], actor_id=ids["admin"])
            database.session.commit()
            final = database.session.get(PettyCashReplenishment, ids["replenishment"])
            fund_balance = petty_cash_ledger_balance(database.session.get(PettyCashAccount, ids["fund"]))
            primary_book = database.session.execute(
                database.select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))
            ).scalar_one()
            fund_gl = _saldo_por_cuenta(ids["fund_account"], primary_book.id)
            bank_gl = _saldo_por_cuenta(ids["bank_account"], primary_book.id)
            first_state = database.session.get(PaymentEntry, first_payment.id)

    assert second.bank_debit_note_id != first_payment.id
    assert final.status == "reembolsado"
    assert first_state.docstatus == 2
    assert fund_balance == Decimal("100")
    assert fund_gl == Decimal("100")
    assert bank_gl == Decimal("-100")
