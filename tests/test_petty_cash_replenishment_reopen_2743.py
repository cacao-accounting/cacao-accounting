# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2743: una reposición rechazada por el banco puede reintentarse."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from cacao_accounting.bancos.services import _reopen_petty_cash_replenishment_for_cancelled_payment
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

FECHA = date(2026, 5, 15)


def test_nota_bancaria_anulada_rea_bre_la_reposicion(entorno_contable_aislado):
    """La reposición vuelve a aprobada y libera los datos del desembolso anulado."""
    del entorno_contable_aislado
    account = Accounts(
        entity="cacao",
        code="PC-2743",
        name="Caja reintento",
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
        name="Fondo reintento",
        currency="NIO",
        is_active=True,
    )
    database.session.add(fund)
    database.session.flush()
    bank = Bank(name="Banco reintento")
    database.session.add(bank)
    database.session.flush()
    bank_account = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name="Cuenta reintento",
        account_no="RT-2743",
        currency="NIO",
        is_active=True,
    )
    database.session.add(bank_account)
    database.session.flush()
    payment = PaymentEntry(
        company="cacao",
        payment_type="debit_note",
        posting_date=FECHA,
        paid_amount=Decimal("100"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=2,
    )
    database.session.add(payment)
    database.session.flush()
    replenishment = PettyCashReplenishment(
        company="cacao",
        petty_cash_id=fund.id,
        transaction_type="replenishment",
        request_date=FECHA,
        posting_date=FECHA,
        amount=Decimal("100"),
        status="reembolsado",
        docstatus=1,
        bank_account_id=bank_account.id,
        bank_debit_note_id=str(payment.id),
        replenished_by="admin-2743",
    )
    admin_id = str(database.session.execute(database.select(User.id).filter_by(user="admin")).scalar_one())
    replenishment.replenished_by = admin_id
    database.session.add(replenishment)
    database.session.commit()

    _reopen_petty_cash_replenishment_for_cancelled_payment(payment)
    database.session.commit()

    persisted = database.session.get(PettyCashReplenishment, replenishment.id)
    assert persisted is not None
    assert persisted.status == "aprobado"
    assert persisted.bank_account_id is None
    assert persisted.bank_debit_note_id is None
    assert persisted.replenished_by is None
