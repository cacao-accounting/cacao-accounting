# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2718: la conciliación muestra partidas del libro pendientes del extracto."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from cacao_accounting.bancos.reconciliation_service import pending_bank_book_items
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    Book,
    GLEntry,
    PaymentEntry,
    Reconciliation,
    ReconciliationItem,
    User,
    database,
)

FECHA = date(2026, 5, 15)


def _escenario() -> dict[str, str]:
    """Cuenta bancaria con un pago pendiente, uno conciliado y un asiento GL."""
    suffix = uuid4().hex[:8]
    gl_account = Accounts(
        entity="cacao",
        code=f"BANK-2718-{suffix}",
        name="Banco conciliación",
        classification="asset",
        account_type="bank",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(gl_account)
    database.session.flush()
    bank = Bank(name=f"Banco 2718 {suffix}")
    database.session.add(bank)
    database.session.flush()
    account = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta 2718 {suffix}",
        account_no=f"CTA-{suffix}",
        currency="NIO",
        is_active=True,
        gl_account_id=gl_account.id,
    )
    database.session.add(account)
    database.session.flush()
    pending_payment = PaymentEntry(
        company="cacao",
        payment_type="pay",
        bank_account_id=account.id,
        posting_date=FECHA,
        paid_amount=Decimal("100"),
        received_amount=Decimal("0"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        document_no=f"PAY-PENDING-{suffix}",
    )
    reconciled_payment = PaymentEntry(
        company="cacao",
        payment_type="pay",
        bank_account_id=account.id,
        posting_date=FECHA,
        paid_amount=Decimal("50"),
        received_amount=Decimal("0"),
        currency="NIO",
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        docstatus=1,
        document_no=f"PAY-DONE-{suffix}",
    )
    database.session.add_all([pending_payment, reconciled_payment])
    database.session.flush()
    reconciliation = Reconciliation(company="cacao", recon_date=FECHA, recon_type="bank")
    database.session.add(reconciliation)
    database.session.flush()
    database.session.add(
        ReconciliationItem(
            reconciliation_id=reconciliation.id,
            reference_type="bank_transaction",
            reference_id=pending_payment.id,
            amount=Decimal("50"),
            allocated_amount=Decimal("50"),
            reconciliation_date=FECHA,
            status="reconciled",
            source_type="bank_transaction",
            source_id=reconciled_payment.id,
            target_type="payment_entry",
            target_id=reconciled_payment.id,
            company="cacao",
            bank_account_id=account.id,
            currency="NIO",
            direction="withdrawal",
        )
    )
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=gl_account.id,
            posting_date=FECHA,
            debit=Decimal("200"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("200"),
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id=f"JOU-{suffix}",
            document_no=f"JOU-MANUAL-{suffix}",
        )
    )
    database.session.commit()
    return {
        "bank": account.id,
        "pending_payment": pending_payment.id,
        "pending_reference": pending_payment.document_no,
        "done_payment": reconciled_payment.id,
    }


def test_partidas_pendientes_incluyen_pagos_y_gl_no_conciliados(entorno_contable_aislado):
    """Se listan los pendientes del libro y se excluyen los ya asignados al extracto."""
    del entorno_contable_aislado
    ids = _escenario()

    items = pending_bank_book_items("cacao", bank_account_id=ids["bank"])
    by_type = {(item.item_type, item.amount) for item in items}

    assert ("payment_entry", Decimal("100.00000000")) in by_type
    assert ("gl_entry", Decimal("200.00000000")) in by_type
    assert all(item.reference != ids["done_payment"] for item in items)
    assert sum((item.amount for item in items), Decimal("0")) == Decimal("300.00000000")


def test_panel_de_conciliacion_lista_las_partidas_del_libro(entorno_contable_aislado):
    """La sección de partidas pendientes se renderiza con la referencia del pago."""
    app = entorno_contable_aislado.app
    ids = _escenario()
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True

    response = client.get("/cash_management/bank-reconciliation", query_string={"company": "cacao"})

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Partidas del libro pendientes de conciliar" in html
    assert str(ids["pending_reference"]) in html
