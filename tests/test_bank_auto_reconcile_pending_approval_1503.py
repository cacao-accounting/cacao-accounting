# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1503: la auto conciliación pendiente de aprobación no se reporta aplicada.

Con revisión independiente, ``reconcile_bank_items()`` devuelve una
``ApprovalRequest`` y no crea partidas. El resultado automático debe identificar
la solicitud pendiente y mantener la transacción sin conciliar.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.bancos import statement_service
from cacao_accounting.bancos.reconciliation_service import BankCandidate, BankReconciliationRequest
from cacao_accounting.config import configuracion
from cacao_accounting.database import (
    ApprovalRequest,
    Bank,
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    Currency,
    Entity,
    Reconciliation,
    ReconciliationItem,
    database,
)


@pytest.fixture
def pending_review_app():
    """Compañía y moneda mínimas para una transacción bancaria real."""
    app = create_app(
        {
            **configuracion,
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        }
    )
    with app.app_context():
        database.create_all()
        database.session.add(Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True))
        database.session.add(
            Entity(code="cacao", name="Cacao", company_name="Cacao", tax_id="J0310000000000", currency="NIO", enabled=True)
        )
        database.session.commit()
    yield app
    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _transaccion_con_regla(app) -> tuple[str, str]:
    """Transacción bancaria y regla automática."""
    suffix = uuid4().hex[:8]
    with app.app_context():
        bank = Bank(name=f"Banco {suffix}", is_active=True)
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name=f"Cuenta {suffix}",
            account_no=f"ACC-{suffix}",
        )
        database.session.add(account)
        database.session.flush()
        transaction = BankTransaction(
            identity_key=f"identity-{suffix}",
            bank_account_id=account.id,
            posting_date=date(2026, 10, 15),
            deposit=Decimal("100"),
            withdrawal=Decimal("0"),
            description="Depósito",
            is_reconciled=False,
        )
        rule = BankMatchingRule(
            company="cacao",
            bank_account_id=account.id,
            name=f"Automática {suffix}",
            days_tolerance=7,
            amount_tolerance=Decimal("0"),
            priority=1,
            is_active=True,
            auto_reconcile=True,
        )
        database.session.add_all([transaction, rule])
        database.session.commit()
        return transaction.id, rule.id


def _candidato() -> BankCandidate:
    return BankCandidate(
        reference_type="payment_entry",
        reference_id="pe-pendiente",
        amount=Decimal("100"),
        posting_date=date(2026, 10, 15),
        reference_no="PE-PENDIENTE",
        score=85,
        status="exact",
    )


def test_resultado_pendiente_identifica_solicitud_y_no_marca_conciliado(pending_review_app, monkeypatch):
    """La aprobación pendiente no se confunde con una conciliación aplicada."""
    transaction_id, rule_id = _transaccion_con_regla(pending_review_app)
    approval = ApprovalRequest(
        id=f"APR-{uuid4().hex[:10]}",
        document_type="bank_reconciliation",
        document_id=transaction_id,
        company_id="cacao",
        requested_by="admin",
        status="Pending Approval",
    )
    eventos: list[tuple[str, str]] = []
    actores: list[str | None] = []
    solicitudes: list[BankReconciliationRequest] = []
    monkeypatch.setattr(statement_service, "find_bank_reconciliation_candidates", lambda *_a, **_k: [_candidato()])

    def reconcile_with_actor(request, *, actor_id=None, **_kwargs):
        solicitudes.append(request)
        actores.append(actor_id)
        return approval

    monkeypatch.setattr(statement_service, "reconcile_bank_items", reconcile_with_actor)
    monkeypatch.setattr(
        statement_service,
        "log_task_event",
        lambda _document, action, message: eventos.append((action, message)),
    )

    with pending_review_app.app_context():
        result = statement_service.auto_reconcile_bank_transaction(transaction_id, actor_id="actor-1503")
        transaction = database.session.get(BankTransaction, transaction_id)
        reconciliations = database.session.query(Reconciliation).count()
        items = database.session.query(ReconciliationItem).count()

    assert result.reconciled is False
    assert result.reason == "pending_approval"
    assert result.approval_request_id == approval.id
    assert result.reconciliation_id is None
    assert result.rule_id == rule_id
    assert result.candidate_reference_id == "pe-pendiente"
    assert result.allocated_amount == Decimal("100")
    assert transaction is not None and transaction.is_reconciled is False
    assert reconciliations == 0
    assert items == 0
    assert len(solicitudes) == 1
    request = solicitudes[0]
    assert request.company == "cacao"
    assert request.reconciliation_date == date(2026, 10, 15)
    assert len(request.matches) == 1
    match = request.matches[0]
    assert match.bank_transaction_id == transaction_id
    assert match.target_type == "payment_entry"
    assert match.target_id == "pe-pendiente"
    assert match.allocated_amount == Decimal("100")
    assert len(eventos) == 1
    assert eventos[0][0] == "pending_approval"
    assert actores == ["actor-1503"]
    assert "pendiente de aprobación" in eventos[0][1]
    assert "aplicada" not in eventos[0][1]
