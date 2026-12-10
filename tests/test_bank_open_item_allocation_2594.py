# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: la conciliación bancaria no sobreasigna una partida abierta.

Un anticipo aprobado conserva saldo no aplicado. Si varios movimientos del
extracto compiten por ese pago, cada asignación debe limitarse al saldo
pendiente del pago y del banco, sin consumir más de lo disponible.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from flask_login import login_user
from sqlalchemy import inspect, select

from cacao_accounting.bancos.reconciliation_service import (
    BankReconciliationMatch,
    BankReconciliationRequest,
    find_bank_reconciliation_candidates,
    reconcile_bank_items,
)
from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankTransaction,
    PaymentEntry,
    ReconciliationItem,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario() -> tuple[list[BankTransaction], PaymentEntry]:
    """Crea un anticipo abierto de 100 y tres depósitos de 60."""
    sufijo = uuid4().hex[:8]
    banco = Bank(name=f"Banco {sufijo}", is_active=True)
    database.session.add(banco)
    database.session.flush()
    cuenta = BankAccount(
        bank_id=banco.id,
        company="cacao",
        account_name=f"Cuenta {sufijo}",
        account_no=sufijo,
        currency="NIO",
        is_active=True,
    )
    database.session.add(cuenta)
    database.session.flush()
    pago = PaymentEntry(
        company="cacao",
        posting_date=FECHA,
        docstatus=1,
        payment_type="receive",
        bank_account_id=cuenta.id,
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        received_amount=Decimal("100"),
        unallocated_amount=Decimal("100"),
    )
    database.session.add(pago)
    database.session.flush()
    movimientos = [
        BankTransaction(
            bank_account_id=cuenta.id,
            posting_date=FECHA,
            deposit=Decimal("60"),
            import_reference=f"extracto-{indice}:1",
        )
        for indice in range(3)
    ]
    database.session.add_all(movimientos)
    database.session.commit()
    return movimientos, pago


def _conciliar(movimiento: BankTransaction, pago: PaymentEntry, importe: Decimal, actor_id: str) -> None:
    """Aplica una conciliación bancaria por el servicio público."""
    reconcile_bank_items(
        BankReconciliationRequest(
            company="cacao",
            reconciliation_date=FECHA,
            matches=[BankReconciliationMatch(movimiento.id, "payment_entry", pago.id, importe)],
        ),
        actor_id=actor_id,
    )
    database.session.commit()


def _candidato(movimiento: BankTransaction, pago: PaymentEntry) -> Decimal | None:
    """Devuelve el importe propuesto para el pago en ese movimiento."""
    candidatos = find_bank_reconciliation_candidates(movimiento.id, days_tolerance=0, amount_tolerance=Decimal("0"))
    for candidato in candidatos:
        if candidato.reference_id == pago.id:
            return candidato.amount
    return None


def test_la_partida_abierta_no_se_asigna_mas_alla_de_su_saldo(entorno_contable_aislado):
    """60 + 40 consumen el anticipo; el tercer movimiento no lo propone."""
    app = entorno_contable_aislado.app
    actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        movimientos, pago = _escenario()

        assert _candidato(movimientos[0], pago) == Decimal("60")
        _conciliar(movimientos[0], pago, Decimal("60"), actor_id)

        assert _candidato(movimientos[1], pago) == Decimal("40")
        _conciliar(movimientos[1], pago, Decimal("40"), actor_id)

        assert _candidato(movimientos[2], pago) is None
        partidas = (
            database.session.execute(
                select(ReconciliationItem).where(
                    ReconciliationItem.target_id == pago.id,
                    ReconciliationItem.status != "cancelled",
                )
            )
            .scalars()
            .all()
        )
        assert len(partidas) == 2
        assert sum(partida.allocated_amount for partida in partidas) == Decimal("100")
