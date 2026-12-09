# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: anular un pago conciliado en período cerrado no desconcilla nada.

El bloqueo del período debe resolverse antes de los hooks que cancelan las
partidas de conciliación y liberan el movimiento bancario. Si una anulación
fallida dejara el movimiento pendiente o las partidas canceladas, el extracto
quedaría disponible para una segunda aplicación.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.bancos.reconciliation_service import bank_transaction_pending_amount
from cacao_accounting.contabilidad.posting_service import PostingError, cancel_document, submit_document
from cacao_accounting.database import (
    AccountingPeriod,
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    CompanyDefaultAccount,
    GLEntry,
    PaymentEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

FECHA = date(2026, 5, 15)


def _escenario_conciliado() -> tuple[str, str]:
    """Crea y postea un pago conciliado con un retiro del extracto."""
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
    bank = Bank(name=f"Banco {uuid4().hex[:6]}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    cuenta = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta {uuid4().hex[:6]}",
        account_no=f"ACC-{uuid4().hex[:6]}",
        currency="NIO",
        gl_account_id=bank_gl.id,
        is_active=True,
    )
    database.session.add(cuenta)
    database.session.flush()
    pago = PaymentEntry(
        company="cacao",
        payment_type="pay",
        party_type="supplier",
        bank_account_id=cuenta.id,
        posting_date=FECHA,
        docstatus=0,
        paid_amount=Decimal("40"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        document_no=f"PAY-2594-{uuid4().hex[:6]}",
    )
    database.session.add(pago)
    database.session.flush()
    movimiento = BankTransaction(
        identity_key=f"BANK-2594-{uuid4().hex[:8]}",
        bank_account_id=cuenta.id,
        posting_date=FECHA,
        withdrawal=Decimal("40"),
        description="Retiro conciliado con el pago",
        is_reconciled=True,
        payment_entry_id=pago.id,
    )
    database.session.add(movimiento)
    database.session.flush()
    conciliacion = Reconciliation(company="cacao", recon_date=FECHA, recon_type="bank")
    database.session.add(conciliacion)
    database.session.flush()
    database.session.add(
        ReconciliationItem(
            reconciliation_id=conciliacion.id,
            reference_type="bank_transaction",
            reference_id=movimiento.id,
            amount=Decimal("40"),
            allocated_amount=Decimal("40"),
            reconciliation_date=FECHA,
            status="reconciled",
            source_type="bank_transaction",
            source_id=movimiento.id,
            target_type="payment_entry",
            target_id=pago.id,
            company="cacao",
            bank_account_id=cuenta.id,
            currency="NIO",
            direction="withdrawal",
        )
    )
    database.session.commit()
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    pago_para_postear = database.session.get(PaymentEntry, pago.id)
    assert pago_para_postear is not None
    with audit_actor(actor.id, actor.name), approved_execution(pago_para_postear, actor.id):
        submit_document(pago_para_postear)
    database.session.commit()
    return str(movimiento.id), str(pago.id)


def _cerrar_periodo() -> None:
    """Cierra el período que contiene la fecha del escenario."""
    periodo = database.session.execute(select(AccountingPeriod).filter_by(id="P2026-05")).scalar_one()
    periodo.is_closed = True
    periodo.status = "closed"
    database.session.commit()


def test_anulacion_en_periodo_cerrado_conserva_la_conciliacion(entorno_contable_aislado):
    """El rechazo por período no cancela partidas ni libera el extracto."""
    app = entorno_contable_aislado.app
    with app.app_context():
        movimiento_id, pago_id = _escenario_conciliado()
        _cerrar_periodo()
        pago = database.session.get(PaymentEntry, pago_id)
        actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        assert pago is not None

        with pytest.raises(PostingError, match="periodo contable cerrado"):
            with audit_actor(actor.id, actor.name), approved_execution(pago, actor.id):
                cancel_document(
                    pago,
                    reason="Anulación bloqueada por período cerrado",
                    actor_user_id=actor.id,
                    cancellation_date=FECHA,
                )
        database.session.rollback()

        movimiento = database.session.get(BankTransaction, movimiento_id)
        partidas = (
            database.session.execute(select(ReconciliationItem).where(ReconciliationItem.source_id == movimiento_id))
            .scalars()
            .all()
        )
        reversas = (
            database.session.execute(select(GLEntry).where(GLEntry.voucher_id == pago_id, GLEntry.is_reversal.is_(True)))
            .scalars()
            .all()
        )

        assert database.session.get(PaymentEntry, pago_id).docstatus == 1
        assert movimiento is not None and movimiento.is_reconciled is True
        assert movimiento.payment_entry_id == pago_id
        assert bank_transaction_pending_amount(movimiento) == Decimal("0")
        assert [partida.status for partida in partidas] == ["reconciled"]
        assert reversas == []
