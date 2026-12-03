# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1228: cancelar un pago recalcula el estado bancario restante.

Un movimiento conciliado contra varios pagos debe conservar
``is_reconciled`` solo si las asignaciones activas restantes cubren su
importe; la referencia singular ``payment_entry_id`` no basta.
"""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import cancel_document, submit_document
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    CompanyDefaultAccount,
    PaymentEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _scenario(amounts: tuple[str, str] = ("40", "60")) -> tuple[str, list[str]]:
    """Crea dos pagos contabilizados y conciliados con un retiro de 100."""
    bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    advance_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1201")).scalar_one_or_none()
    if advance_gl is None:
        advance_gl = Accounts(
            entity="cacao",
            code="1201",
            name="Anticipos a proveedores",
            classification="asset",
            account_type="supplier_advance",
            group=False,
            active=True,
            enabled=True,
        )
        database.session.add(advance_gl)
        database.session.flush()
    defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
    defaults.supplier_advance_account_id = advance_gl.id
    bank = Bank(name="Banco 1228", is_active=True)
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name="Cuenta 1228",
        account_no="ACC-1228",
        currency="NIO",
        gl_account_id=bank_gl.id,
    )
    database.session.add(account)
    database.session.flush()
    payments = []
    for index, amount in enumerate(amounts, start=1):
        payment = PaymentEntry(
            company="cacao",
            payment_type="pay",
            party_type="supplier",
            bank_account_id=account.id,
            posting_date=FECHA,
            docstatus=0,
            paid_amount=Decimal(amount),
            currency="NIO",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            document_no=f"PAY-1228-{index}",
        )
        database.session.add(payment)
        database.session.flush()
        payments.append(str(payment.id))
    transaction = BankTransaction(
        identity_key="BANK-1228",
        bank_account_id=account.id,
        posting_date=FECHA,
        withdrawal=Decimal("100"),
        description="Movimiento conciliado con dos pagos",
        is_reconciled=True,
        payment_entry_id=payments[0],
    )
    database.session.add(transaction)
    database.session.flush()
    reconciliation = Reconciliation(company="cacao", recon_date=FECHA, recon_type="bank")
    database.session.add(reconciliation)
    database.session.flush()
    for payment_id, amount in zip(payments, amounts, strict=True):
        database.session.add(
            ReconciliationItem(
                reconciliation_id=reconciliation.id,
                reference_type="bank_transaction",
                reference_id=transaction.id,
                amount=Decimal(amount),
                allocated_amount=Decimal(amount),
                reconciliation_date=FECHA,
                status="reconciled",
                source_type="bank_transaction",
                source_id=transaction.id,
                target_type="payment_entry",
                target_id=payment_id,
                company="cacao",
                bank_account_id=account.id,
                currency="NIO",
                direction="withdrawal",
            )
        )
    database.session.commit()
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    for payment_id in payments:
        payment_to_post = database.session.get(PaymentEntry, payment_id)
        assert payment_to_post is not None
        with audit_actor(actor.id, actor.name), approved_execution(payment_to_post, actor.id):
            submit_document(payment_to_post)
        database.session.commit()
    return str(transaction.id), payments


def _cancel_payment(payment_id: str) -> None:
    """Cancela un pago aprobado a través del servicio público de posting."""
    payment = database.session.get(PaymentEntry, payment_id)
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    assert payment is not None
    with audit_actor(actor.id, actor.name), approved_execution(payment, actor.id):
        cancel_document(
            payment,
            reason="Reversión de pago del escenario bancario",
            actor_user_id=actor.id,
            cancellation_date=FECHA,
        )
    database.session.commit()


@pytest.mark.parametrize("cancelled_index", [0, 1])
def test_cancelar_un_pago_deja_el_movimiento_pendiente(entorno_contable_aislado, cancelled_index):
    """Con solo 40 o 60 asignados de 100 el movimiento vuelve a pendiente."""
    app = entorno_contable_aislado.app
    with app.app_context():
        transaction_id, payments = _scenario()
        cancelled_id = payments[cancelled_index]
        remaining_id = payments[1 - cancelled_index]

        _cancel_payment(cancelled_id)

        transaction = database.session.get(BankTransaction, transaction_id)
        assert transaction is not None
        assert database.session.get(PaymentEntry, cancelled_id).docstatus == 2
        assert transaction.is_reconciled is False
        assert transaction.payment_entry_id == remaining_id
        statuses = dict(
            database.session.execute(
                select(ReconciliationItem.target_id, ReconciliationItem.status).where(
                    ReconciliationItem.source_id == transaction_id
                )
            ).all()
        )
        assert statuses[cancelled_id] == "cancelled"
        assert statuses[remaining_id] == "reconciled"


def test_cancelar_todas_las_asignaciones_limpia_la_referencia(entorno_contable_aislado):
    """Al cancelar los dos pagos el movimiento queda pendiente y sin pago."""
    app = entorno_contable_aislado.app
    with app.app_context():
        transaction_id, payments = _scenario()

        for payment_id in payments:
            _cancel_payment(payment_id)

        transaction = database.session.get(BankTransaction, transaction_id)
        assert transaction is not None
        assert all(database.session.get(PaymentEntry, payment_id).docstatus == 2 for payment_id in payments)
        assert transaction.is_reconciled is False
        assert transaction.payment_entry_id is None


def test_cancelar_pago_legacy_sin_partidas_limpia_el_movimiento(entorno_contable_aislado):
    """Un movimiento descubierto solo por payment_entry_id conserva el contrato previo."""
    app = entorno_contable_aislado.app
    with app.app_context():
        transaction_id, payments = _scenario()
        database.session.execute(
            database.update(ReconciliationItem)
            .where(ReconciliationItem.source_id == transaction_id)
            .values(status="cancelled")
        )
        transaction = database.session.get(BankTransaction, transaction_id)
        transaction.is_reconciled = True
        transaction.payment_entry_id = payments[0]
        database.session.commit()

        _cancel_payment(payments[0])

        transaction = database.session.get(BankTransaction, transaction_id)
        assert transaction is not None
        assert database.session.get(PaymentEntry, payments[0]).docstatus == 2
        assert transaction.is_reconciled is False
        assert transaction.payment_entry_id is None
