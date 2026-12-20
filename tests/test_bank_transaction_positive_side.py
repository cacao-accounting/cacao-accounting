# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1556/#1806: el monto bancario se resuelve por el lado positivo."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.bancos import statement_service
from cacao_accounting.bancos.reconciliation_service import BankCandidate
from cacao_accounting.database import (
    Bank,
    BankAccount,
    BankMatchingRule,
    BankTransaction,
    Currency,
    PaymentEntry,
    database,
)


def _withdrawal_transaction() -> BankTransaction:
    """Crea una transacción válida con depósito en cero y retiro positivo."""
    suffix = uuid4().hex[:8]
    bank = Bank(name=f"Banco {suffix}", is_active=True)
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(
        bank_id=bank.id,
        company="cacao",
        account_name=f"Cuenta {suffix}",
        account_no=f"ACC-{suffix}",
        currency="NIO",
    )
    database.session.add(account)
    database.session.flush()
    transaction = BankTransaction(
        identity_key=f"identity-{suffix}",
        bank_account_id=account.id,
        posting_date=date(2026, 5, 15),
        deposit=Decimal("0"),
        withdrawal=Decimal("125"),
        description="Pago de servicios",
        is_reconciled=False,
    )
    database.session.add(transaction)
    database.session.commit()
    return transaction


def test_pantalla_de_conciliacion_muestra_el_retiro_positivo(app, authenticated_client):
    """La tabla y el monto sugerido no toman el depósito en cero."""
    with app.app_context():
        transaction = _withdrawal_transaction()
        transaction_id = transaction.id
    client = authenticated_client("admin")

    response = client.get("/cash_management/bank-reconciliation?company=cacao")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    amount_input = re.search(
        rf'<input\b(?=[^>]*\bname="amount_{re.escape(transaction_id)}")(?=[^>]*\bvalue="([^"]+)")[^>]*>',
        body,
    )
    assert amount_input is not None
    assert Decimal(amount_input.group(1)) == Decimal("125")
    assert "<td>NIO 125.00</td>" in body
    assert 'value="125.00"' in body
    assert 'value="0.00"' in body


def test_conciliacion_formatea_importes_segun_precision_de_moneda(app, authenticated_client):
    """Jinja formatting follows each bank currency's configured decimal places."""
    with app.app_context():
        database.session.add(Currency(code="TST", name="Moneda de prueba", decimals=3, active=True, default=False))
        database.session.flush()
        bank = Bank(name="Banco tres decimales")
        database.session.add(bank)
        database.session.flush()
        account = BankAccount(
            bank_id=bank.id,
            company="cacao",
            account_name="Cuenta tres decimales",
            account_no=f"TST-{uuid4().hex[:8]}",
            currency="TST",
        )
        database.session.add(account)
        database.session.flush()
        transaction = BankTransaction(
            identity_key=f"identity-{uuid4().hex}",
            bank_account_id=account.id,
            posting_date=date(2026, 5, 15),
            deposit=Decimal("125.125"),
            withdrawal=Decimal("0"),
            description="Depósito de prueba",
            is_reconciled=False,
        )
        database.session.add(transaction)
        database.session.commit()
        transaction_id = transaction.id

    response = authenticated_client("admin").get("/cash_management/bank-reconciliation?company=cacao")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "<td>TST 125.125</td>" in body
    assert re.search(
        rf'<input\b(?=[^>]*\bname="amount_{re.escape(transaction_id)}")'
        rf'(?=[^>]*\bvalue="125\.125")(?=[^>]*\bstep="0\.001")[^>]*>',
        body,
    )
    assert re.search(
        rf'<input\b(?=[^>]*\bname="difference_{re.escape(transaction_id)}")'
        rf'(?=[^>]*\bvalue="0\.000")(?=[^>]*\bstep="0\.001")[^>]*>',
        body,
    )


def test_selector_de_candidatos_muestra_numero_documento_y_moneda(app, authenticated_client):
    """Candidate options use the readable document number and bank currency."""
    with app.app_context():
        transaction = _withdrawal_transaction()
        document_no = f"QA01-BCRN-{uuid4().hex[:8]}"
        database.session.add(
            PaymentEntry(
                company="cacao",
                posting_date=transaction.posting_date,
                docstatus=1,
                payment_type="pay",
                bank_account_id=transaction.bank_account_id,
                paid_amount=Decimal("125"),
                currency="NIO",
                document_no=document_no,
            )
        )
        database.session.commit()

    response = authenticated_client("admin").get("/cash_management/bank-reconciliation?company=cacao")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert document_no in body
    assert "NIO 125.00" in body


def test_autoconciliacion_usa_el_retiro_positivo(app, monkeypatch):
    """El servicio concilia 125 y no cero cuando el depósito está en cero."""
    with app.app_context():
        transaction = _withdrawal_transaction()
        database.session.add(
            BankMatchingRule(
                company="cacao",
                bank_account_id=transaction.bank_account_id,
                name="Regla exacta",
                days_tolerance=0,
                amount_tolerance=Decimal("0"),
                priority=1,
                is_active=True,
                auto_reconcile=True,
            )
        )
        database.session.commit()
        transaction_id = transaction.id

    candidate = BankCandidate(
        reference_type="payment_entry",
        reference_id="pe-1",
        amount=Decimal("125"),
        posting_date=date(2026, 5, 15),
        reference_no="PE-1",
        score=100,
        status="exact",
    )
    asignado: dict[str, Decimal] = {}

    monkeypatch.setattr(statement_service, "find_bank_reconciliation_candidates", lambda *_args, **_kwargs: [candidate])

    def _reconciliar(request, **_kwargs):
        asignado["amount"] = request.matches[0].allocated_amount
        return SimpleNamespace(id="rec-1")

    monkeypatch.setattr(statement_service, "reconcile_bank_items", _reconciliar)

    with app.app_context():
        result = statement_service.auto_reconcile_bank_transaction(transaction_id)

        assert asignado["amount"] == Decimal("125")
        assert result.allocated_amount == Decimal("125")
        assert result.reconciled is True
