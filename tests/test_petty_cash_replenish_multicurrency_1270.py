# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1270: la reposición de caja chica admite banco en otra moneda con tasa."""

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
    CompanyDefaultAccount,
    ExchangeRate,
    Book,
    GLEntry,
    PaymentEntry,
    PettyCashAccount,
    PettyCashReplenishment,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Fondo NIO, banco USD y una tasa USD -> NIO vigente."""
    suffix = uuid4().hex[:8]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-NIO-{suffix}",
        name="Caja chica multimoneda",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    bank_account = Accounts(
        entity="cacao",
        code=f"BK-USD-{suffix}",
        name="Banco USD multiconeda",
        classification="asset",
        account_type="bank",
        currency="USD",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([fund_account, bank_account])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Caja multiconeda {suffix}",
        currency="NIO",
        float_amount=Decimal("500"),
        is_default=False,
        is_active=True,
    )
    bank = Bank(name=f"Banco multimoneda {suffix}")
    database.session.add_all([fund, bank])
    database.session.flush()
    account = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta USD {suffix}",
        account_no=f"USD-{suffix}",
        currency="USD",
        is_active=True,
        gl_account_id=bank_account.id,
    )
    database.session.add(account)
    database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36"), date=FECHA))
    replenishment = PettyCashReplenishment(
        company="cacao",
        petty_cash_id=fund.id,
        request_date=FECHA,
        amount=Decimal("360"),
        status="aprobado",
        docstatus=1,
    )
    database.session.add(replenishment)
    database.session.flush()
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    database.session.commit()
    return {
        "fund": fund.id,
        "bank": account.id,
        "replenishment": replenishment.id,
        "admin": str(admin.id),
        "fund_account": fund_account.id,
        "bank_account": bank_account.id,
    }


def test_reposicion_en_usd_acredita_el_fondo_en_nio(entorno_contable_aislado):
    """360 NIO se pagan como 10 USD y el GL del fondo recibe 360 NIO."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()
        admin = database.session.get(User, ids["admin"])

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            result = replenish_petty_cash(
                replenishment,
                bank_account_id=ids["bank"],
                actor_id=ids["admin"],
                disbursement_date=date(2026, 5, 16),
            )
            payment_id = result.bank_debit_note_id
            payment = database.session.get(PaymentEntry, payment_id)
            fund = database.session.get(PettyCashAccount, ids["fund"])
            balance = petty_cash_ledger_balance(fund)
            book = database.session.execute(
                database.select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))
            ).scalar_one()
            entries = (
                database.session.execute(
                    database.select(GLEntry).filter_by(
                        voucher_id=payment_id,
                        voucher_type="payment_entry",
                        ledger_id=book.id,
                    )
                )
                .scalars()
                .all()
            )

    assert str(result.id) == ids["replenishment"]
    assert balance == Decimal("360")
    fund_lines = [entry for entry in entries if entry.account_id == ids["fund_account"]]
    bank_lines = [entry for entry in entries if entry.account_id == ids["bank_account"]]
    assert len(fund_lines) == 1 and len(bank_lines) == 1
    assert fund_lines[0].debit == Decimal("360")
    assert fund_lines[0].debit_in_account_currency == Decimal("360")
    assert bank_lines[0].credit == Decimal("360")
    assert bank_lines[0].credit_in_account_currency == Decimal("10")
    assert payment is not None
    assert payment.currency == "USD"
    assert payment.posting_date == date(2026, 5, 16)
    assert payment.paid_amount == Decimal("10")
    assert payment.base_paid_amount == Decimal("360")
    assert payment.exchange_rate == Decimal("36")
    bank_payment = database.session.get(type(replenishment), ids["replenishment"])
    assert bank_payment.bank_debit_note_id == payment_id


def test_residuo_de_cuantizacion_se_registra_en_redondeo(entorno_contable_aislado):
    """720 NIO a tasa 37: el fondo recibe 720, el banco 19,46 USD y 0,02 va a redondeo."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()
        rate = database.session.execute(
            database.select(ExchangeRate).where(
                ExchangeRate.origin == "USD",
                ExchangeRate.destination == "NIO",
                ExchangeRate.date == FECHA,
            )
        ).scalar_one()
        rate.rate = Decimal("37")
        replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
        replenishment.amount = Decimal("720")
        rounding = Accounts(
            entity="cacao",
            code=f"RND-{uuid4().hex[:8]}",
            name="Diferencia de redondeo",
            classification="expense",
            account_type="rounding",
            currency="NIO",
            active=True,
            enabled=True,
            group=False,
        )
        database.session.add(rounding)
        database.session.flush()
        defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_rounding_account_id = rounding.id
        database.session.commit()
        admin = database.session.get(User, ids["admin"])
        rounding_id = rounding.id

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            result = replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])
            payment_id = result.bank_debit_note_id
            book = database.session.execute(
                database.select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))
            ).scalar_one()
            entries = (
                database.session.execute(
                    database.select(GLEntry).filter_by(
                        voucher_id=payment_id,
                        voucher_type="payment_entry",
                        ledger_id=book.id,
                    )
                )
                .scalars()
                .all()
            )

    by_account = {entry.account_id: entry for entry in entries}
    assert by_account[ids["fund_account"]].debit == Decimal("720.00000000")
    assert by_account[ids["bank_account"]].credit == Decimal("720.02000000")
    assert by_account[rounding_id].debit == Decimal("0.02000000")


def test_reposicion_resuelve_tasa_a_la_fecha_de_desembolso(entorno_contable_aislado):
    """La conversión bancaria usa la tasa vigente a la fecha real del desembolso."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()
        database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal("40"), date=date(2026, 5, 16)))
        database.session.commit()
        admin = database.session.get(User, ids["admin"])

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            result = replenish_petty_cash(
                replenishment,
                bank_account_id=ids["bank"],
                actor_id=ids["admin"],
                disbursement_date=date(2026, 5, 16),
            )
            payment = database.session.get(PaymentEntry, result.bank_debit_note_id)

    assert payment is not None
    assert payment.posting_date == date(2026, 5, 16)
    assert payment.exchange_rate == Decimal("40")
    assert payment.paid_amount == Decimal("9")
    assert payment.base_paid_amount == Decimal("360")


def test_reposicion_sin_tasa_se_bloquea(entorno_contable_aislado):
    """Banco USD y fondo NIO sin tasa vigente no generan un pago parcial."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _escenario()
        database.session.query(ExchangeRate).delete()
        database.session.commit()
        admin = database.session.get(User, ids["admin"])
        payments_before = database.session.query(PaymentEntry).count()

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            with pytest.raises(ValueError):
                replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])
            database.session.expire_all()
            assert database.session.query(PaymentEntry).count() == payments_before
            persistida = database.session.get(PettyCashReplenishment, ids["replenishment"])
            assert persistida.bank_debit_note_id is None
            assert persistida.status == "aprobado"
