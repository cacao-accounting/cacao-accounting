# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2651: la reposición de caja chica completa el movimiento banco -> fondo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask_login import login_user

from cacao_accounting.bancos.services import petty_cash_ledger_balance, replenish_petty_cash
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    PaymentEntry,
    PettyCashAccount,
    PettyCashReplenishment,
    User,
    database,
)
from cacao_accounting.internal_control_service import petty_cash_replenishment_settlement

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Fondo NIO con banco NIO y una reposición aprobada de 100."""
    suffix = uuid4().hex[:8]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-{suffix}",
        name="Caja chica reposición",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    bank_account = Accounts(
        entity="cacao",
        code=f"BK-{suffix}",
        name="Banco reposición",
        classification="asset",
        account_type="bank",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([fund_account, bank_account])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Fondo reposición {suffix}",
        currency="NIO",
        float_amount=Decimal("500"),
        is_default=False,
        is_active=True,
    )
    bank = Bank(name=f"Banco reposición {suffix}")
    database.session.add_all([fund, bank])
    database.session.flush()
    bank_target = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta reposición {suffix}",
        account_no=f"AC-{suffix}",
        currency="NIO",
        is_active=True,
        gl_account_id=bank_account.id,
    )
    database.session.add(bank_target)
    replenishment = PettyCashReplenishment(
        company="cacao",
        petty_cash_id=fund.id,
        request_date=FECHA,
        amount=Decimal("100"),
        status="aprobado",
        approved_by=None,
        docstatus=1,
    )
    database.session.add(replenishment)
    database.session.flush()
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    database.session.commit()
    return {
        "fund": fund.id,
        "bank": bank_target.id,
        "replenishment": replenishment.id,
        "admin": str(admin.id),
    }


def _reponer(app, ids: dict[str, str]) -> PettyCashReplenishment:
    """Ejecuta la reposición como el administrador autenticado."""
    with app.app_context():
        admin = database.session.get(User, ids["admin"])
    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            return replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])


def test_reposicion_completa_movimiento_bancario_con_controles_activos(entorno_contable_aislado):
    """La transición legítima se autoriza de forma acotada y deja el fondo repuesto."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        ids = _escenario()

    _reponer(app, ids)

    with app.app_context():
        persisted = database.session.get(PettyCashReplenishment, ids["replenishment"])
        assert persisted is not None
        assert persisted.status == "reembolsado"
        assert persisted.bank_account_id == ids["bank"]
        assert persisted.bank_debit_note_id
        assert persisted.replenished_by == ids["admin"]
        payment = database.session.get(PaymentEntry, persisted.bank_debit_note_id)
        assert payment is not None
        assert payment.payment_type == "debit_note"
        assert petty_cash_ledger_balance(database.session.get(PettyCashAccount, ids["fund"])) == Decimal("100")


def test_reposicion_no_autoriza_reescribir_el_importe(entorno_contable_aislado):
    """El alcance de la transición no abre la escritura de cifras financieras."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        ids = _escenario()
        replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
        replenishment.amount = Decimal("1")
        with petty_cash_replenishment_settlement(replenishment):
            with pytest.raises(ValueError, match="inmutables"):
                database.session.commit()
        database.session.rollback()
        persisted = database.session.get(PettyCashReplenishment, ids["replenishment"])
        assert persisted is not None
        assert persisted.amount == Decimal("100")


def test_reposicion_no_autoriza_un_estado_distinto_al_movimiento(entorno_contable_aislado):
    """La autorización exige el estado que corresponde al tipo de movimiento."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        ids = _escenario()
        replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
        replenishment.bank_account_id = ids["bank"]
        replenishment.bank_debit_note_id = "nota-de-debito"
        replenishment.status = "cancelado"
        with petty_cash_replenishment_settlement(replenishment):
            with pytest.raises(ValueError, match="inmutables"):
                database.session.commit()
        database.session.rollback()
        persisted = database.session.get(PettyCashReplenishment, ids["replenishment"])
        assert persisted is not None
        assert persisted.status == "aprobado"
        assert persisted.bank_debit_note_id is None
