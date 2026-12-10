# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2594: la conciliación manual queda registrada en AuditTrail.

La ruta automática registra su propio evento con el detalle de la regla. La
conciliación aplicada por el servicio compartido debía dejar la misma evidencia
sin duplicarla en un reintento idempotente.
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
    reconcile_bank_items,
)
from cacao_accounting.database import (
    AuditTrail,
    Bank,
    BankAccount,
    BankTransaction,
    PaymentEntry,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario() -> tuple[str, str]:
    """Crea un depósito de 100 y un cobro aprobado por el mismo importe."""
    sufijo = uuid4().hex[:8]
    banco = Bank(name=f"Banco auditoría {sufijo}", is_active=True)
    database.session.add(banco)
    database.session.flush()
    cuenta = BankAccount(
        bank_id=banco.id,
        company="cacao",
        account_name=f"Cuenta auditoría {sufijo}",
        account_no=f"AUD-{sufijo}",
        currency="NIO",
        is_active=True,
    )
    database.session.add(cuenta)
    database.session.flush()
    movimiento = BankTransaction(
        bank_account_id=cuenta.id,
        posting_date=FECHA,
        deposit=Decimal("100"),
        import_reference=f"auditoria-{sufijo}:1",
    )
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
        document_no=f"COB-AUD-{sufijo}",
    )
    database.session.add_all([movimiento, pago])
    database.session.commit()
    return str(movimiento.id), str(pago.id)


def test_la_conciliacion_manual_registra_evento_y_el_replay_no_lo_duplica(entorno_contable_aislado):
    """Una sola partida reconciled genera un evento y un replay no agrega otro."""
    app = entorno_contable_aislado.app
    with app.app_context():
        movimiento_id, pago_id = _escenario()
        actor_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
        request = BankReconciliationRequest(
            company="cacao",
            reconciliation_date=FECHA,
            matches=[BankReconciliationMatch(movimiento_id, "payment_entry", pago_id, Decimal("100"))],
        )

    with app.test_request_context("/"):
        login_user(database.session.get(User, actor_id))
        reconcile_bank_items(request, actor_id=actor_id)
        database.session.commit()
        eventos = (
            database.session.execute(
                select(AuditTrail).where(
                    AuditTrail.document_type == "bank_transaction",
                    AuditTrail.document_id == movimiento_id,
                )
            )
            .scalars()
            .all()
        )

        assert len(eventos) == 1
        assert eventos[0].action == "reconciled"
        assert pago_id in (eventos[0].comment or "")

        with app.test_request_context("/"):
            login_user(database.session.get(User, actor_id))
            reconcile_bank_items(request, actor_id=actor_id)
            database.session.commit()

        despues = (
            database.session.execute(
                select(AuditTrail).where(
                    AuditTrail.document_type == "bank_transaction",
                    AuditTrail.document_id == movimiento_id,
                )
            )
            .scalars()
            .all()
        )
        assert len(despues) == 1


def test_la_ruta_automatica_no_duplica_su_evento(entorno_contable_aislado):
    """La auto conciliación conserva un único evento con el detalle de la regla."""
    from cacao_accounting.bancos.statement_service import auto_reconcile_bank_transaction
    from cacao_accounting.database import BankMatchingRule, User
    from flask_login import login_user

    app = entorno_contable_aislado.app
    actor = None
    with app.app_context():
        movimiento_id, pago_id = _escenario()
        database.session.add(
            BankMatchingRule(
                company="cacao",
                name=f"Regla auditoría {uuid4().hex[:6]}",
                days_tolerance=0,
                amount_tolerance=Decimal("0"),
                priority=1,
                is_active=True,
                auto_reconcile=True,
            )
        )
        database.session.commit()
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()

    with app.test_request_context("/"):
        login_user(actor)
        resultado = auto_reconcile_bank_transaction(movimiento_id, actor_id=str(actor.id))
        database.session.commit()

    with app.app_context():
        eventos = (
            database.session.execute(
                select(AuditTrail).where(
                    AuditTrail.document_type == "bank_transaction",
                    AuditTrail.document_id == movimiento_id,
                )
            )
            .scalars()
            .all()
        )

    assert resultado.reconciled is True
    assert len(eventos) == 1
    assert eventos[0].action == "reconciled"
    assert "matching" in (eventos[0].comment or "")
