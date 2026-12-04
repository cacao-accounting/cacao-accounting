# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Regressions for unsupported approval document types (#1022)."""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import (
    ApprovalAction,
    ApprovalMatrix,
    ApprovalRequest,
    CacaoConfig,
    User,
    database,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("CACAO_ACCOUNTING_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"},
    reason="El motor de aprobaciones es una función de Cloud.",
)


def _enable_approval_for_admin(doctype: str, admin: User) -> None:
    """Enable a final approval level for the isolated company's admin."""
    database.session.add(CacaoConfig(key="approval_engine_enabled_cacao", value="true"))
    database.session.add(
        ApprovalMatrix(
            company_id="cacao",
            document_type=doctype,
            user_id=admin.id,
            min_amount=0,
            max_amount=None,
            approval_level=1,
            enabled=True,
        )
    )
    database.session.flush()


def test_solicitud_doctype_sin_dispatch_falla_antes_de_persistir(entorno_contable_aislado):
    """Una regla histórica sin despacho no puede crear una solicitud pendiente."""
    from cacao_accounting.database import Bank, BankAccount, BankTransaction

    with entorno_contable_aislado.app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        bank = Bank(name=f"Banco {uuid4().hex[:8]}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name="Cuenta de prueba",
            account_no=f"APP-{uuid4().hex[:10]}",
            is_active=True,
        )
        database.session.add(account)
        database.session.flush()
        transaction = BankTransaction(
            bank_account_id=account.id,
            identity_key=f"approval-{uuid4().hex}",
            posting_date=date(2026, 5, 15),
            withdrawal=Decimal("5"),
            description="Movimiento manual para prueba de despacho",
        )
        transaction.company = "cacao"
        database.session.add(transaction)
        _enable_approval_for_admin("bank_transaction", admin)
        database.session.commit()
        transaction_id = transaction.id

        with pytest.raises(ValueError, match="no tiene flujo de envío"):
            ApprovalEngine.request_approval(transaction, actor=admin)

        solicitudes = (
            database.session.execute(
                database.select(ApprovalRequest).filter_by(document_type="bank_transaction", document_id=transaction_id)
            )
            .scalars()
            .all()
        )
        assert solicitudes == []
        database.session.expire_all()
        persisted_transaction = database.session.get(BankTransaction, transaction_id)
        assert persisted_transaction is not None
        assert persisted_transaction.withdrawal == Decimal("5")


def test_doctype_sin_dispatch_falla_sin_marcar_solicitud_aprobada(entorno_contable_aislado):
    """An unsupported configured doctype cannot silently complete its approval."""
    from cacao_accounting.database import Bank, BankAccount, BankTransaction

    with entorno_contable_aislado.app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        bank = Bank(name=f"Banco {uuid4().hex[:8]}")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name="Cuenta de prueba",
            account_no=f"APP-{uuid4().hex[:10]}",
            is_active=True,
        )
        database.session.add(account)
        database.session.flush()
        transaction = BankTransaction(
            bank_account_id=account.id,
            identity_key=f"approval-{uuid4().hex}",
            posting_date=date(2026, 5, 15),
            withdrawal=Decimal("5"),
            description="Movimiento manual para prueba de despacho",
        )
        transaction.company = "cacao"
        database.session.add(transaction)
        database.session.flush()
        request = ApprovalRequest(
            document_type="bank_transaction",
            document_id=transaction.id,
            company_id="cacao",
            requested_by=admin.id,
            current_level=1,
            required_level=1,
            status="Pending Approval",
        )
        database.session.add(request)
        _enable_approval_for_admin("bank_transaction", admin)
        database.session.commit()

        try:
            with pytest.raises(ValueError, match="no tiene flujo de envío"):
                ApprovalEngine.approve(transaction, admin, request=request)
        finally:
            database.session.rollback()

        persisted_request = database.session.get(ApprovalRequest, request.id)
        persisted_transaction = database.session.get(BankTransaction, transaction.id)
        actions = (
            database.session.execute(database.select(ApprovalAction).filter_by(approval_request_id=request.id)).scalars().all()
        )
        assert persisted_request is not None and persisted_request.status == "Pending Approval"
        assert persisted_transaction is not None
        assert actions == []
