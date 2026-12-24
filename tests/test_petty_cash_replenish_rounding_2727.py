# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2727: el residuo de cuantización de la reposición va a redondeo.

El fondo conserva su importe documental exacto, la pata bancaria refleja la
salida real en la moneda del banco y el residuo de cuantización, de cualquier
signo, se contabiliza en la cuenta de redondeo configurada dentro de cada
libro, sin romper el balance por libro ni por grupo de moneda.
"""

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
    CompanyDefaultAccount,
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


def _escenario(rate: str, amount: str, *, libro_usd: bool = False) -> dict[str, str]:
    """Fondo NIO, banco USD, tasa vigente y libro adicional opcional."""
    suffix = uuid4().hex[:8]
    fund_account = Accounts(
        entity="cacao",
        code=f"PC-NIO-{suffix}",
        name="Caja chica redondeo",
        classification="asset",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    bank_account = Accounts(
        entity="cacao",
        code=f"BK-USD-{suffix}",
        name="Banco USD redondeo",
        classification="asset",
        account_type="bank",
        currency="USD",
        active=True,
        enabled=True,
        group=False,
    )
    rounding_account = Accounts(
        entity="cacao",
        code=f"RND-{suffix}",
        name="Diferencia de redondeo",
        classification="expense",
        account_type="rounding",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add_all([fund_account, bank_account, rounding_account])
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_account.id,
        name=f"Caja redondeo {suffix}",
        currency="NIO",
        float_amount=Decimal("500"),
        is_default=False,
        is_active=True,
    )
    bank = Bank(name=f"Banco redondeo {suffix}")
    database.session.add_all([fund, bank])
    database.session.flush()
    bank_account_row = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta USD {suffix}",
        account_no=f"USD-{suffix}",
        currency="USD",
        is_active=True,
        gl_account_id=bank_account.id,
    )
    database.session.add(bank_account_row)
    database.session.add(ExchangeRate(origin="USD", destination="NIO", rate=Decimal(rate), date=FECHA))
    defaults = database.session.execute(database.select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.default_rounding_account_id = rounding_account.id
    if libro_usd:
        database.session.add(
            Book(
                entity="cacao",
                code=f"U{suffix[:6]}",
                name=f"Libro USD {suffix}",
                status="activo",
                is_primary=False,
                currency="USD",
            )
        )
    replenishment = PettyCashReplenishment(
        company="cacao",
        petty_cash_id=fund.id,
        request_date=FECHA,
        amount=Decimal(amount),
        status="aprobado",
        docstatus=1,
    )
    database.session.add(replenishment)
    database.session.flush()
    admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
    database.session.commit()
    return {
        "fund": fund.id,
        "bank": bank_account_row.id,
        "replenishment": replenishment.id,
        "admin": str(admin.id),
        "fund_account": fund_account.id,
        "bank_account": bank_account.id,
        "rounding_account": rounding_account.id,
    }


def _libro_entries(payment_id: str, book_id: str) -> list[GLEntry]:
    """Lee los asientos del pago para un libro concreto."""
    return (
        database.session.execute(
            database.select(GLEntry).filter_by(
                voucher_id=payment_id,
                voucher_type="payment_entry",
                ledger_id=book_id,
            )
        )
        .scalars()
        .all()
    )


@pytest.mark.parametrize(
    ("amount", "bank_amount", "residuo", "lado_redondeo"),
    [
        ("720", Decimal("19.46"), Decimal("0.02"), "debit"),
        ("100", Decimal("2.70"), Decimal("0.10"), "credit"),
    ],
)
def test_residuo_de_cualquier_signo_se_contabiliza_en_redondeo(
    entorno_contable, amount, bank_amount, residuo, lado_redondeo
):
    """Tasa 37: el fondo recibe su importe exacto y el residuo va a redondeo."""
    app = entorno_contable.app
    with app.app_context():
        ids = _escenario("37", amount)
        admin = database.session.get(User, ids["admin"])

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            result = replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])
            payment_id = result.bank_debit_note_id
            fund = database.session.get(PettyCashAccount, ids["fund"])
            balance = petty_cash_ledger_balance(fund)
            book = database.session.execute(
                database.select(Book).where(Book.entity == "cacao", Book.is_primary.is_(True))
            ).scalar_one()
            entries = _libro_entries(payment_id, book.id)

    by_account = {entry.account_id: entry for entry in entries}
    assert balance == Decimal(amount)
    assert by_account[ids["fund_account"]].debit == Decimal(amount)
    assert by_account[ids["bank_account"]].credit == bank_amount * Decimal("37")
    rounding = by_account[ids["rounding_account"]]
    if lado_redondeo == "debit":
        assert rounding.debit == residuo
        assert rounding.credit == Decimal("0")
    else:
        assert rounding.credit == residuo
        assert rounding.debit == Decimal("0")
    assert sum((entry.debit for entry in entries), Decimal("0")) == sum((entry.credit for entry in entries), Decimal("0"))


def test_residuo_multilibro_balancea_cada_libro(entorno_contable):
    """Con libros NIO y USD cada libro balancea y el fondo recibe 100 NIO."""
    app = entorno_contable.app
    with app.app_context():
        ids = _escenario("37", "100", libro_usd=True)
        admin = database.session.get(User, ids["admin"])

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            result = replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])
            payment_id = result.bank_debit_note_id
            books = (
                database.session.execute(database.select(Book).where(Book.entity == "cacao", Book.status == "activo"))
                .scalars()
                .all()
            )
            entries_by_book = {book.id: _libro_entries(payment_id, book.id) for book in books}
            entries_by_currency = {book.currency: entries_by_book[book.id] for book in books}
            fund = database.session.get(PettyCashAccount, ids["fund"])
            balance = petty_cash_ledger_balance(fund)

    assert balance == Decimal("100")
    assert Decimal("100") in {entry.debit for entry in entries_by_currency["NIO"] if entry.account_id == ids["fund_account"]}
    for currency, entries in entries_by_currency.items():
        debit = sum((entry.debit for entry in entries), Decimal("0"))
        credit = sum((entry.credit for entry in entries), Decimal("0"))
        assert debit == credit, f"libro {currency} no balancea: {debit} != {credit}"
    usd_entries = entries_by_currency["USD"]
    bank_credits = sum(
        (entry.credit_in_account_currency for entry in usd_entries if entry.account_id == ids["bank_account"]),
        Decimal("0"),
    )
    assert bank_credits == Decimal("2.70")


def test_reversion_de_la_reposicion_no_duplica_el_fondo(entorno_contable):
    """Anular la nota revierte el residuo y deja el fondo en su saldo previo."""
    app = entorno_contable.app
    with app.app_context():
        ids = _escenario("37", "100")
        admin = database.session.get(User, ids["admin"])

    with app.test_request_context("/"):
        login_user(admin)
        with app.app_context():
            replenishment = database.session.get(PettyCashReplenishment, ids["replenishment"])
            result = replenish_petty_cash(replenishment, bank_account_id=ids["bank"], actor_id=ids["admin"])
            payment = database.session.get(PaymentEntry, result.bank_debit_note_id)
            assert petty_cash_ledger_balance(database.session.get(PettyCashAccount, ids["fund"])) == Decimal("100")
            cancel_document(
                payment,
                reason="Rechazo bancario",
                actor_user_id=ids["admin"],
                cancellation_date=FECHA,
            )
            database.session.commit()
            fund = database.session.get(PettyCashAccount, ids["fund"])
            balance = petty_cash_ledger_balance(fund)
            reopened = database.session.get(PettyCashReplenishment, ids["replenishment"])

    assert balance == Decimal("0")
    assert reopened.status == "aprobado"
    assert reopened.bank_debit_note_id is None
