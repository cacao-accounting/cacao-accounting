# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1318: las asignaciones sin contexto resuelven cuenta, moneda y compañía.

El backfill sin consumidores se retiró (`40453d45`). Los consumidores deben
seguir resolviendo las partidas legacy por su transacción fuente y omitir las
irreconocibles, además de rechazar monedas incompatibles.
"""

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
    _allocated_for_source,
    _allocated_for_target,
    _validate_target_allocation_currency,
    bank_transaction_pending_amount,
    reconcile_bank_items,
)
from cacao_accounting.bancos.services import _refresh_bank_transaction_reconciliation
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


@pytest.fixture
def conciliacion_legacy(app, entorno_contable):
    """Crea una transacción bancaria con asignaciones legacy y huérfanas."""
    del entorno_contable
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco = Bank(name=f"Banco {sufijo}", is_active=True)
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            bank_id=banco.id,
            company="cacao",
            account_name=f"Cuenta {sufijo}",
            account_no=f"ACC-{sufijo}",
            currency="NIO",
        )
        database.session.add(cuenta)
        database.session.flush()
        transaccion = BankTransaction(
            identity_key=f"legacy-{sufijo}",
            bank_account_id=cuenta.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("0"),
            withdrawal=Decimal("100"),
            is_reconciled=False,
        )
        database.session.add(transaccion)
        database.session.flush()
        conciliacion = Reconciliation(company="cacao", recon_date=date(2026, 5, 15), recon_type="bank")
        database.session.add(conciliacion)
        database.session.flush()
        target_id = f"target-{sufijo}"
        database.session.add_all(
            [
                ReconciliationItem(
                    reconciliation_id=conciliacion.id,
                    reference_type="payment_entry",
                    reference_id=target_id,
                    amount=Decimal("100"),
                    allocated_amount=Decimal("40"),
                    status="reconciled",
                    source_type="bank_transaction",
                    source_id=transaccion.id,
                    target_type="payment_entry",
                    target_id=target_id,
                    bank_account_id=None,
                    currency=None,
                ),
                ReconciliationItem(
                    reconciliation_id=conciliacion.id,
                    reference_type="payment_entry",
                    reference_id=target_id,
                    amount=Decimal("100"),
                    allocated_amount=Decimal("60"),
                    status="reconciled",
                    source_type="bank_transaction",
                    source_id=f"inexistente-{sufijo}",
                    target_type="payment_entry",
                    target_id=target_id,
                    bank_account_id=cuenta.id,
                    currency=None,
                ),
            ]
        )
        database.session.commit()
        ids = {"cuenta": cuenta.id, "transaccion": transaccion.id, "target": target_id, "reconciliacion": conciliacion.id}
    yield ids
    with app.app_context():
        database.session.execute(
            database.delete(ReconciliationItem).where(ReconciliationItem.reconciliation_id == ids["reconciliacion"])
        )
        conciliacion = database.session.get(Reconciliation, ids["reconciliacion"])
        if conciliacion is not None:
            database.session.delete(conciliacion)
        transaccion = database.session.get(BankTransaction, ids["transaccion"])
        if transaccion is not None:
            database.session.delete(transaccion)
        cuenta = database.session.get(BankAccount, ids["cuenta"])
        if cuenta is not None:
            database.session.delete(cuenta)
        database.session.commit()


def test_backfill_sin_consumidores_permanece_retirado():
    """El único mecanismo activo es la resolución en los consumidores."""
    from cacao_accounting.bancos import reconciliation_service

    assert not hasattr(reconciliation_service, "backfill_reconciliation_item_context")


def test_allocated_for_target_resuelve_contexto_ausente(app, conciliacion_legacy):
    """La partida legacy cae a su transacción y la huérfana usa la pierna guardada."""
    with app.app_context():
        total = _allocated_for_target(
            "payment_entry", conciliacion_legacy["target"], bank_account_id=conciliacion_legacy["cuenta"]
        )

    assert total == Decimal("100")


def test_validacion_de_moneda_admite_legacy_y_rechaza_incompatibles(app, conciliacion_legacy):
    """Sin moneda guardada se resuelve por la fuente; con moneda distinta se rechaza."""
    with app.app_context():
        transaccion = database.session.get(BankTransaction, conciliacion_legacy["transaccion"])

        _validate_target_allocation_currency("payment_entry", conciliacion_legacy["target"], transaccion)

        primera = (
            database.session.execute(
                database.select(ReconciliationItem).filter_by(reconciliation_id=conciliacion_legacy["reconciliacion"])
            )
            .scalars()
            .first()
        )
        primera.currency = "USD"
        database.session.commit()

        with pytest.raises(BankReconciliationError, match="otra moneda"):
            _validate_target_allocation_currency("payment_entry", conciliacion_legacy["target"], transaccion)


def test_aplicacion_concilia_destino_con_contexto_legacy(app, entorno_contable, conciliacion_legacy):
    """El flujo de aplicación incluye asignaciones sin cuenta ni moneda guardadas."""
    with app.app_context():
        with app.test_request_context("/"):
            admin_id = str(inspect(entorno_contable.admin_user).identity[0])
            login_user(database.session.get(User, admin_id))
            pago = PaymentEntry(
                company="cacao",
                posting_date=date(2026, 5, 15),
                docstatus=1,
                payment_type="receive",
                bank_account_id=conciliacion_legacy["cuenta"],
                currency="NIO",
                received_amount=Decimal("200"),
            )
            database.session.add(pago)
            database.session.flush()
            partidas = database.session.execute(
                database.select(ReconciliationItem).filter_by(reconciliation_id=conciliacion_legacy["reconciliacion"])
            ).scalars()
            for partida in partidas:
                partida.target_id = pago.id
                partida.reference_id = pago.id
            transaccion_nueva = BankTransaction(
                identity_key=f"legacy-apply-{uuid4().hex[:8]}",
                bank_account_id=conciliacion_legacy["cuenta"],
                posting_date=date(2026, 5, 15),
                deposit=Decimal("100"),
                withdrawal=Decimal("0"),
            )
            database.session.add(transaccion_nueva)
            database.session.flush()

            conciliacion = reconcile_bank_items(
                BankReconciliationRequest(
                    company="cacao",
                    reconciliation_date=date(2026, 5, 15),
                    matches=[BankReconciliationMatch(transaccion_nueva.id, "payment_entry", pago.id, Decimal("100"))],
                )
            )

            asignacion = database.session.execute(
                database.select(ReconciliationItem).filter_by(source_id=transaccion_nueva.id)
            ).scalar_one()
            assert conciliacion.id == asignacion.reconciliation_id
            assert asignacion.bank_account_id == conciliacion_legacy["cuenta"]
            assert asignacion.currency == "NIO"
            assert asignacion.allocated_amount == Decimal("100")
        database.session.rollback()


@pytest.fixture
def conciliacion_legacy_sin_allocated(app, active_amounts=(Decimal("60"),)):
    """Crea partidas legacy con ``allocated_amount=NULL`` y su transacción."""
    sufijo = uuid4().hex[:8]
    with app.app_context():
        banco = Bank(name=f"Banco legacy {sufijo}", is_active=True)
        database.session.add(banco)
        database.session.flush()
        cuenta = BankAccount(
            bank_id=banco.id,
            company="cacao",
            account_name=f"Cuenta legacy {sufijo}",
            account_no=f"ACC-L-{sufijo}",
            currency="NIO",
        )
        database.session.add(cuenta)
        database.session.flush()
        transaccion = BankTransaction(
            identity_key=f"legacy-null-{sufijo}",
            bank_account_id=cuenta.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("0"),
            withdrawal=Decimal("100"),
            is_reconciled=False,
        )
        database.session.add(transaccion)
        database.session.flush()
        conciliacion = Reconciliation(company="cacao", recon_date=date(2026, 5, 15), recon_type="bank")
        database.session.add(conciliacion)
        database.session.flush()
        targets: list[str] = []
        items: list[ReconciliationItem] = []
        for index, amount in enumerate(active_amounts, start=1):
            target_id = f"target-legacy-{sufijo}-{index}"
            targets.append(target_id)
            items.append(
                ReconciliationItem(
                    reconciliation_id=conciliacion.id,
                    reference_type="payment_entry",
                    reference_id=target_id,
                    amount=amount,
                    allocated_amount=None,
                    status="reconciled",
                    source_type="bank_transaction",
                    source_id=transaccion.id,
                    target_type="payment_entry",
                    target_id=target_id,
                    bank_account_id=cuenta.id,
                    currency="NIO",
                )
            )
        items.append(
            ReconciliationItem(
                reconciliation_id=conciliacion.id,
                reference_type="payment_entry",
                reference_id=f"target-cancelled-{sufijo}",
                amount=Decimal("40"),
                allocated_amount=None,
                status="cancelled",
                source_type="bank_transaction",
                source_id=transaccion.id,
                target_type="payment_entry",
                target_id=f"target-cancelled-{sufijo}",
                bank_account_id=cuenta.id,
                currency="NIO",
            )
        )
        database.session.add_all(items)
        database.session.commit()
        ids = {
            "cuenta": cuenta.id,
            "transaccion": transaccion.id,
            "reconciliacion": conciliacion.id,
            "targets": targets,
        }
    yield ids
    with app.app_context():
        database.session.execute(
            database.delete(ReconciliationItem).where(ReconciliationItem.reconciliation_id == ids["reconciliacion"])
        )
        conciliacion = database.session.get(Reconciliation, ids["reconciliacion"])
        if conciliacion is not None:
            database.session.delete(conciliacion)
        transaccion = database.session.get(BankTransaction, ids["transaccion"])
        if transaccion is not None:
            database.session.delete(transaccion)
        cuenta = database.session.get(BankAccount, ids["cuenta"])
        if cuenta is not None:
            database.session.delete(cuenta)
        database.session.commit()


def test_allocated_for_source_cuenta_el_importe_legacy(app, conciliacion_legacy_sin_allocated):
    """Una partida con allocated NULL aporta su amount al pendiente."""
    ids = conciliacion_legacy_sin_allocated
    with app.app_context():
        transaccion = database.session.get(BankTransaction, ids["transaccion"])
        assert _allocated_for_source(ids["transaccion"]) == Decimal("60")
        assert bank_transaction_pending_amount(transaccion) == Decimal("40")


def test_allocated_for_target_cuenta_el_importe_legacy(app, conciliacion_legacy_sin_allocated):
    """El destino también reconoce la partida heredada con allocated NULL."""
    ids = conciliacion_legacy_sin_allocated
    with app.app_context():
        total = _allocated_for_target("payment_entry", ids["targets"][0], bank_account_id=ids["cuenta"])
        assert total == Decimal("60")


def test_refresco_marca_conciliada_con_partidas_legacy_completas(app, conciliacion_legacy_sin_allocated):
    """Dos partidas legacy activas cubren la transacción y la marcan conciliada."""
    ids = conciliacion_legacy_sin_allocated
    with app.app_context():
        database.session.add(
            ReconciliationItem(
                reconciliation_id=ids["reconciliacion"],
                reference_type="payment_entry",
                reference_id="target-legacy-extra",
                amount=Decimal("40"),
                allocated_amount=None,
                status="reconciled",
                source_type="bank_transaction",
                source_id=ids["transaccion"],
                target_type="payment_entry",
                target_id="target-legacy-extra",
                bank_account_id=ids["cuenta"],
                currency="NIO",
            )
        )
        database.session.commit()
        transaccion = database.session.get(BankTransaction, ids["transaccion"])
        _refresh_bank_transaction_reconciliation(transaccion)
        assert transaccion.is_reconciled is True
        assert transaccion.payment_entry_id == ids["targets"][0]
