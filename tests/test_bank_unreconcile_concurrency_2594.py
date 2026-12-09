# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2594: dos anulaciones concurrentes sobre el mismo movimiento bancario.

Cada pago conciliado se cancela en su propia sesión. El lock del movimiento
debe serializar ambos procesos: ninguna partida se duplica y, al final, el
extracto queda pendiente en lugar de consumido por una asignación cancelada.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest

from test_purchase_receipt_return_cancel_postgresql import _seed

from cacao_accounting import create_app
from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.bancos.reconciliation_service import bank_transaction_pending_amount
from cacao_accounting.config import configuracion
from cacao_accounting.contabilidad.posting_service import cancel_document, post_payment_entry
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    PaymentEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

pytestmark = pytest.mark.database

FECHA = date(2026, 5, 15)


def _app(tmp_path):
    """App sobre una base SQLite de archivo para que dos sesiones compitan."""
    return create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'unreconcile-2594.sqlite'}",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                **configuracion.get("SQLALCHEMY_ENGINE_OPTIONS", {}),
                "pool_size": 4,
                "max_overflow": 0,
                "connect_args": {"timeout": 30},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "SECRET_KEY": "test-2594-unreconcile",
            "MODO_ESCRITORIO": False,
        }
    )


def _escenario(app) -> tuple[str, list[str], str]:
    """Postea dos pagos conciliados con un mismo retiro de 100."""
    suffix = uuid4().hex[:6]
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        banco_gl = database.session.execute(database.select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        bank = Bank(name=f"Banco {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        origen = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name=f"Origen {suffix}",
            account_no=f"O-{suffix}",
            currency="NIO",
            gl_account_id=banco_gl.id,
            is_active=True,
        )
        destino = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name=f"Destino {suffix}",
            account_no=f"D-{suffix}",
            currency="NIO",
            gl_account_id=banco_gl.id,
            is_active=True,
        )
        database.session.add_all([origen, destino])
        database.session.flush()
        pagos: list[str] = []
        for importe in ("40", "60"):
            pago = PaymentEntry(
                company="cacao",
                payment_type="internal_transfer",
                bank_account_id=origen.id,
                target_bank_account_id=destino.id,
                posting_date=FECHA,
                paid_amount=Decimal(importe),
                received_amount=Decimal(importe),
                currency="NIO",
                transaction_currency="NIO",
                base_currency="NIO",
                exchange_rate=Decimal("1"),
                docstatus=1,
                document_no=f"PAY-2594-{importe}-{suffix}",
            )
            database.session.add(pago)
            database.session.flush()
            with audit_actor(admin.id, admin.name), approved_execution(pago, admin.id):
                post_payment_entry(pago, ledger_code="FISCAL")
            pagos.append(str(pago.id))
        movimiento = BankTransaction(
            identity_key=f"BANK-2594-{uuid4().hex}",
            bank_account_id=origen.id,
            posting_date=FECHA,
            withdrawal=Decimal("100"),
            description="Retiro conciliado con dos pagos",
            is_reconciled=True,
            payment_entry_id=pagos[0],
        )
        database.session.add(movimiento)
        database.session.flush()
        conciliacion = Reconciliation(company="cacao", recon_date=FECHA, recon_type="bank")
        database.session.add(conciliacion)
        database.session.flush()
        for pago_id, importe in zip(pagos, ("40", "60"), strict=True):
            database.session.add(
                ReconciliationItem(
                    reconciliation_id=conciliacion.id,
                    reference_type="bank_transaction",
                    reference_id=movimiento.id,
                    amount=Decimal(importe),
                    allocated_amount=Decimal(importe),
                    reconciliation_date=FECHA,
                    status="reconciled",
                    source_type="bank_transaction",
                    source_id=movimiento.id,
                    target_type="payment_entry",
                    target_id=pago_id,
                    company="cacao",
                    bank_account_id=origen.id,
                    currency="NIO",
                    direction="withdrawal",
                )
            )
        database.session.commit()
        return str(movimiento.id), pagos, str(admin.id)


def _cancelar_concurrentemente(app, pago_id: str, admin_id: str, barrera: Barrier) -> str | None:
    """Cancela un pago en su propia sesión y devuelve el error si falla."""
    with app.app_context():
        try:
            pago = database.session.get(PaymentEntry, pago_id)
            actor = database.session.get(User, admin_id)
            assert pago is not None and actor is not None
            barrera.wait(timeout=20)
            with audit_actor(actor.id, actor.name), approved_execution(pago, actor.id):
                cancel_document(
                    pago,
                    reason="Anulación concurrente de prueba",
                    actor_user_id=actor.id,
                    cancellation_date=FECHA,
                )
            database.session.commit()
        except Exception as exc:  # noqa: BLE001 - se reporta el error al hilo principal
            database.session.rollback()
            return f"{type(exc).__name__}: {exc}"
        finally:
            database.session.remove()
    return None


def test_anulaciones_concurrentes_no_duplican_partidas_ni_consumen_el_movimiento(tmp_path):
    """Ambas anulaciones se serializan y el extracto termina pendiente."""
    app = _app(tmp_path)
    _seed(app)
    movimiento_id, pagos, admin_id = _escenario(app)
    barrera = Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as workers:
        futuros = [workers.submit(_cancelar_concurrentemente, app, pago_id, admin_id, barrera) for pago_id in pagos]
        errores = [futuro.result(timeout=90) for futuro in futuros]

    with app.app_context():
        movimiento = database.session.get(BankTransaction, movimiento_id)
        partidas = (
            database.session.execute(database.select(ReconciliationItem).where(ReconciliationItem.source_id == movimiento_id))
            .scalars()
            .all()
        )

        assert errores == [None, None]
        assert all(database.session.get(PaymentEntry, pago_id).docstatus == 2 for pago_id in pagos)
        assert len(partidas) == 2
        assert all(partida.status == "cancelled" for partida in partidas)
        assert movimiento is not None
        assert movimiento.is_reconciled is False
        assert movimiento.payment_entry_id is None
        assert bank_transaction_pending_amount(movimiento) == Decimal("100")
