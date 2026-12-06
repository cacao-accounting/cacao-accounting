# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William Jose Moreno Reyes

"""#1303: cada pierna de una transferencia conserva su saldo conciliable."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask_login import login_user
from sqlalchemy import inspect

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationError,
    BankReconciliationMatch,
    BankReconciliationRequest,
    reconcile_bank_items,
)
from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankTransaction,
    PaymentEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)

FECHA = date(2026, 5, 15)
IMPORTE = Decimal("250")


def _transferencia_con_movimientos(cantidad_movimientos_origen: int = 1):
    """Crea las dos cuentas y sus movimientos bancarios para una transferencia."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco transferencia {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    source = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Origen {suffix}",
        account_no=f"ORI-{suffix}",
        currency="NIO",
        is_active=True,
    )
    target = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Destino {suffix}",
        account_no=f"DST-{suffix}",
        currency="NIO",
        is_active=True,
    )
    database.session.add_all([source, target])
    database.session.flush()
    payment = PaymentEntry(
        company="cacao",
        payment_type="internal_transfer",
        bank_account_id=source.id,
        target_bank_account_id=target.id,
        posting_date=FECHA,
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        paid_amount=IMPORTE,
        base_paid_amount=IMPORTE,
        received_amount=IMPORTE,
        base_received_amount=IMPORTE,
        docstatus=1,
        document_no=f"TRF-{suffix}",
    )
    database.session.add(payment)
    database.session.flush()
    source_transactions = []
    for index in range(cantidad_movimientos_origen):
        transaction = BankTransaction(
            identity_key=f"TRF-1303-{suffix}-ORI-{index}",
            bank_account_id=source.id,
            posting_date=FECHA,
            deposit=Decimal("0"),
            withdrawal=Decimal("150") if cantidad_movimientos_origen > 1 else IMPORTE,
            reference_number=f"OUT-{index}",
            is_reconciled=False,
        )
        database.session.add(transaction)
        source_transactions.append(transaction)
    target_transaction = BankTransaction(
        identity_key=f"TRF-1303-{suffix}-DST",
        bank_account_id=target.id,
        posting_date=FECHA,
        deposit=IMPORTE,
        withdrawal=Decimal("0"),
        reference_number="IN",
        is_reconciled=False,
    )
    database.session.add(target_transaction)
    database.session.commit()
    return source, target, payment, source_transactions, target_transaction


def test_concilia_ambas_piernas_de_transferencia_en_una_solicitud(entorno_contable_aislado):
    """Los acumulados de salida y entrada no se descuentan entre sí."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        user = database.session.get(User, actor_id)
        assert user is not None
        login_user(user)
        source, target, payment, source_transactions, target_transaction = _transferencia_con_movimientos()

        reconciliation = reconcile_bank_items(
            BankReconciliationRequest(
                company="cacao",
                reconciliation_date=FECHA,
                matches=[
                    BankReconciliationMatch(source_transactions[0].id, "payment_entry", payment.id, IMPORTE),
                    BankReconciliationMatch(target_transaction.id, "payment_entry", payment.id, IMPORTE),
                ],
            )
        )
        rows = (
            database.session.execute(
                database.select(ReconciliationItem)
                .filter_by(reconciliation_id=reconciliation.id)
                .order_by(ReconciliationItem.bank_account_id)
            )
            .scalars()
            .all()
        )

        assert len(rows) == 2
        items_by_account = {row.bank_account_id: row for row in rows}
        assert {
            account_id: (
                item.source_id,
                item.target_id,
                item.allocated_amount,
                item.currency,
                item.direction,
            )
            for account_id, item in items_by_account.items()
        } == {
            source.id: (source_transactions[0].id, payment.id, IMPORTE, "NIO", "withdrawal"),
            target.id: (target_transaction.id, payment.id, IMPORTE, "NIO", "deposit"),
        }
        assert len({row.reconciliation_id for row in rows}) == 1
        assert database.session.get(BankTransaction, source_transactions[0].id).is_reconciled is True
        assert database.session.get(BankTransaction, target_transaction.id).is_reconciled is True
        assert database.session.get(BankTransaction, source_transactions[0].id).payment_entry_id == payment.id
        assert database.session.get(BankTransaction, target_transaction.id).payment_entry_id == payment.id


def test_saldo_de_una_pierna_no_reduce_el_saldo_de_la_otra(entorno_contable_aislado):
    """Una conciliación previa del retiro no consume el saldo de depósito del mismo pago."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        user = database.session.get(User, actor_id)
        assert user is not None
        login_user(user)
        source, target, payment, source_transactions, target_transaction = _transferencia_con_movimientos()

        source_reconciliation = reconcile_bank_items(
            BankReconciliationRequest(
                company="cacao",
                reconciliation_date=FECHA,
                matches=[
                    BankReconciliationMatch(source_transactions[0].id, "payment_entry", payment.id, IMPORTE),
                ],
            )
        )
        target_reconciliation = reconcile_bank_items(
            BankReconciliationRequest(
                company="cacao",
                reconciliation_date=FECHA,
                matches=[
                    BankReconciliationMatch(target_transaction.id, "payment_entry", payment.id, IMPORTE),
                ],
            )
        )

        items = (
            database.session.execute(
                database.select(ReconciliationItem)
                .where(ReconciliationItem.target_id == payment.id)
                .order_by(ReconciliationItem.bank_account_id)
            )
            .scalars()
            .all()
        )
        assert len(items) == 2
        assert {item.bank_account_id: (item.allocated_amount, item.currency, item.direction) for item in items} == {
            source.id: (IMPORTE, "NIO", "withdrawal"),
            target.id: (IMPORTE, "NIO", "deposit"),
        }
        assert {item.reconciliation_id for item in items} == {source_reconciliation.id, target_reconciliation.id}
        assert database.session.get(BankTransaction, source_transactions[0].id).is_reconciled is True
        assert database.session.get(BankTransaction, target_transaction.id).is_reconciled is True


def test_mantiene_limite_de_saldo_al_acumular_dos_movimientos_de_la_misma_pierna(entorno_contable_aislado):
    """Separar las piernas no permite asignar más que el importe de una pierna."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        user = database.session.get(User, actor_id)
        assert user is not None
        login_user(user)
        _source, _target, payment, source_transactions, _target_transaction = _transferencia_con_movimientos(2)
        reconciliation_ids_before = set(database.session.execute(database.select(Reconciliation.id)).scalars())

        with pytest.raises(BankReconciliationError, match="monto excede el saldo pendiente del documento destino"):
            reconcile_bank_items(
                BankReconciliationRequest(
                    company="cacao",
                    reconciliation_date=FECHA,
                    matches=[
                        BankReconciliationMatch(transaction.id, "payment_entry", payment.id, Decimal("150"))
                        for transaction in source_transactions
                    ],
                )
            )
        database.session.rollback()

        assert set(database.session.execute(database.select(Reconciliation.id)).scalars()) == reconciliation_ids_before
        transaction_ids = [transaction.id for transaction in source_transactions]
        assert (
            database.session.execute(
                database.select(ReconciliationItem).where(ReconciliationItem.source_id.in_(transaction_ids))
            )
            .scalars()
            .all()
            == []
        )
        assert all(
            not database.session.get(BankTransaction, transaction_id).is_reconciled for transaction_id in transaction_ids
        )
