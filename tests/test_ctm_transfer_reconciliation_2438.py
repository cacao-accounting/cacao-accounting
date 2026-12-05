# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: transferencia, conciliación bilateral y cancelación CTM por HTTP."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select

from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    BankTransaction,
    GLEntry,
    PaymentEntry,
    ReconciliationItem,
    User,
    database,
)
from cacao_accounting.imports.adapters.bank_statement import BankStatementAdapter


def _authenticated_client(environment):
    """Authenticate the seeded administrator on the isolated application."""
    client = environment.app.test_client()
    with environment.app.app_context():
        user_id = str(inspect(environment.admin_user).identity[0])
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def _bank_accounts(environment, marker: str) -> tuple[str, str]:
    """Create two company bank accounts with valid, currency-matched GL accounts."""
    with environment.app.app_context():
        bank = Bank(name=f"Banco de prueba {marker}", is_active=True)
        source_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
        source_gl.active = True
        source_gl.enabled = True
        source_gl.group = False
        target_gl = Accounts(
            entity="cacao",
            code=f"B{marker[:10]}",
            name="Banco destino CTM",
            classification="asset",
            account_type="bank",
            active=True,
            enabled=True,
            group=False,
            currency="NIO",
        )
        database.session.add_all([bank, target_gl])
        database.session.flush()
        source = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name="Banco origen CTM",
            account_no=f"O-{marker[:12]}",
            gl_account_id=source_gl.id,
            currency="NIO",
            is_active=True,
        )
        target = BankAccount(
            company="cacao",
            bank_id=bank.id,
            account_name="Banco destino CTM",
            account_no=f"D-{marker[:12]}",
            gl_account_id=target_gl.id,
            currency="NIO",
            is_active=True,
        )
        database.session.add_all([source, target])
        database.session.commit()
        return str(source.id), str(target.id)


def _persist_statement_rows(environment, account_ids: tuple[str, str], marker: str, user_id: str) -> list[str]:
    """Persist synthetic statement rows through the public import adapter."""
    source_id, target_id = account_ids
    rows = [
        {
            "bank_account_id": source_id,
            "posting_date": "2026-05-15",
            "reference_number": f"OUT-{marker}",
            "description": "Transferencia saliente",
            "withdrawal": "100",
        },
        {
            "bank_account_id": target_id,
            "posting_date": "2026-05-15",
            "reference_number": f"IN-{marker}",
            "description": "Transferencia entrante",
            "deposit": "100",
        },
    ]
    adapter = BankStatementAdapter()
    with environment.app.app_context():
        assert all(adapter.validate_row(row) == [] for row in rows)
        document = adapter.build_document(rows, {"company_id": "cacao", "created_by": user_id})
        adapter.persist_document(document)
        environment.app.extensions["sqlalchemy"].session.commit()
        transactions = (
            database.session.execute(
                select(BankTransaction).where(BankTransaction.reference_number.in_([row["reference_number"] for row in rows]))
            )
            .scalars()
            .all()
        )
        assert len(transactions) == 2
        return [str(transaction.id) for transaction in transactions]


@pytest.mark.parametrize(
    ("environment_fixture", "desktop_mode"),
    [
        ("entorno_contable_sqlite_persistente", True),
        ("entorno_contable_sqlite_persistente", False),
        ("entorno_contable_postgresql", False),
    ],
    ids=["desktop-sqlite", "cloud-sqlite", "cloud-postgresql"],
)
def test_transferencia_y_conciliacion_bilateral_se_cancelan_sin_perder_evidencia(request, environment_fixture, desktop_mode):
    """HTTP transfer and reconciliation cancel append-only and release both bank rows."""
    environment = request.getfixturevalue(environment_fixture)
    app = environment.app
    app.config["MODO_ESCRITORIO"] = desktop_mode
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    marker = uuid4().hex[:10].upper()
    account_ids = _bank_accounts(environment, marker)
    client = _authenticated_client(environment)

    created = client.post(
        "/cash_management/payment/transfer/new",
        data={
            "payment_type": "internal_transfer",
            "company": "cacao",
            "bank_account_id": account_ids[0],
            "target_bank_account_id": account_ids[1],
            "posting_date": "2026-05-15",
            "paid_amount": "100",
            "currency": "NIO",
            "base_currency": "NIO",
            "exchange_rate": "1",
            "mode_of_payment": "transfer",
            "reference_no": f"CTM-{marker}",
        },
    )
    assert created.status_code == 302
    with app.app_context():
        payment = database.session.execute(select(PaymentEntry).filter_by(reference_no=f"CTM-{marker}")).scalar_one()
        payment_id = str(payment.id)
        user_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

    submitted = client.post(f"/cash_management/payment/{payment_id}/submit")
    assert submitted.status_code == 302
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 1
        original_gl_ids = set(database.session.scalars(select(GLEntry.id).filter_by(voucher_id=payment_id)).all())
        assert len(original_gl_ids) == 4

    transaction_ids = _persist_statement_rows(environment, account_ids, marker, user_id)
    reconciled = client.post(
        "/cash_management/bank-reconciliation/apply",
        data={
            "company": "cacao",
            "reconciliation_date": "2026-05-15",
            **{"bank_transaction_id": transaction_ids},
            **{f"target_{transaction_id}": f"payment_entry:{payment_id}" for transaction_id in transaction_ids},
            **{f"amount_{transaction_id}": "100" for transaction_id in transaction_ids},
            **{f"difference_{transaction_id}": "0" for transaction_id in transaction_ids},
        },
    )
    assert reconciled.status_code == 302
    with app.app_context():
        items = (
            database.session.execute(select(ReconciliationItem).where(ReconciliationItem.source_id.in_(transaction_ids)))
            .scalars()
            .all()
        )
        assert len(items) == 2
        assert all(item.target_id == payment_id and item.status == "reconciled" for item in items)
        assert all(database.session.get(BankTransaction, transaction_id).is_reconciled for transaction_id in transaction_ids)

    cancelled = client.post(
        f"/cash_management/payment/{payment_id}/cancel",
        data={"reason": "Cancelar transferencia de prueba", "cancellation_date": date(2026, 5, 15).isoformat()},
    )
    assert cancelled.status_code == 302
    with app.app_context():
        payment = database.session.get(PaymentEntry, payment_id)
        assert payment is not None and payment.docstatus == 2
        items = (
            database.session.execute(select(ReconciliationItem).where(ReconciliationItem.source_id.in_(transaction_ids)))
            .scalars()
            .all()
        )
        assert len(items) == 2 and all(item.status == "cancelled" for item in items)
        transactions = [database.session.get(BankTransaction, transaction_id) for transaction_id in transaction_ids]
        assert all(not transaction.is_reconciled and transaction.payment_entry_id is None for transaction in transactions)
        gl_rows = database.session.scalars(select(GLEntry).filter_by(voucher_id=payment_id)).all()
        assert original_gl_ids <= {row.id for row in gl_rows}
        assert len(gl_rows) == 8
        for ledger_id in {row.ledger_id for row in gl_rows}:
            book_rows = [row for row in gl_rows if row.ledger_id == ledger_id]
            assert sum((row.debit - row.credit for row in book_rows), Decimal("0")) == Decimal("0")
