# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2719: entrega de custodia con arqueo y cierre controlado del fondo."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.services import (
    create_petty_cash_reconciliation,
    create_petty_cash_replenishment,
    reconcile_petty_cash,
    update_petty_cash_account,
)
from cacao_accounting.database import (
    Accounts,
    AuditTrail,
    Book,
    GLEntry,
    PettyCashAccount,
    PettyCashExpense,
    PettyCashReplenishment,
    User,
    database,
)

HOY = date.today()


def _fondo(cash: Decimal = Decimal("1000")) -> dict[str, str]:
    """Fondo NIO con saldo GL y una apertura vigente."""
    suffix = uuid4().hex[:8]
    account = Accounts(
        entity="cacao",
        code=f"PC-2719-{suffix}",
        name="Caja custodio",
        account_type="petty_cash",
        classification="asset",
        currency="NIO",
        group=False,
        active=True,
        enabled=True,
    )
    database.session.add(account)
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=account.id,
        name=f"Fondo custodio {suffix}",
        currency="NIO",
        float_amount=Decimal("1000"),
        is_active=True,
    )
    database.session.add(fund)
    database.session.flush()
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=account.id,
            posting_date=HOY,
            debit=cash,
            credit=Decimal("0"),
            debit_in_account_currency=cash,
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id=f"OPEN-{suffix}",
        )
    )
    database.session.add(
        PettyCashReplenishment(
            company="cacao",
            petty_cash_id=fund.id,
            transaction_type="opening",
            request_date=HOY,
            posting_date=HOY,
            amount=Decimal("1000"),
            status="abierto",
            docstatus=1,
        )
    )
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    return {"fund": fund.id, "account": account.id, "admin": admin_id}


def _aprobar_arqueo(fund_id: str, counted: Decimal, actor_id: str) -> None:
    """Crea y confirma un arqueo para la fecha de hoy."""
    reconciliation = create_petty_cash_reconciliation(
        company="cacao",
        petty_cash_id=fund_id,
        reconciliation_date=HOY,
        counted_cash=counted,
    )
    reconcile_petty_cash(reconciliation, actor_id=actor_id)


def test_cambio_de_custodio_exige_arqueo_y_registra_trazabilidad(entorno_contable_aislado):
    """Sin conciliación aprobada no hay entrega; con ella queda la auditoría."""
    del entorno_contable_aislado
    ids = _fondo()
    fund = database.session.get(PettyCashAccount, ids["fund"])

    with pytest.raises(ValueError, match="conciliación aprobada"):
        update_petty_cash_account(fund, custodian_id=ids["admin"], actor_id=ids["admin"])
    database.session.rollback()

    _aprobar_arqueo(ids["fund"], Decimal("1000"), ids["admin"])
    fund = database.session.get(PettyCashAccount, ids["fund"])
    updated = update_petty_cash_account(fund, custodian_id=ids["admin"], actor_id=ids["admin"])

    assert updated.custodian_id == ids["admin"]
    audit = (
        database.session.execute(
            select(AuditTrail).where(AuditTrail.document_id == ids["fund"], AuditTrail.action == "updated")
        )
        .scalars()
        .all()
    )
    assert audit
    assert "custodian_id" in (audit[-1].changes_json or "")


def test_cierre_rechaza_gastos_pendientes_y_luego_persiste(entorno_contable_aislado):
    """El cierre no deja obligaciones; al resolverlas la solicitud queda guardada."""
    del entorno_contable_aislado
    ids = _fondo()
    expense = PettyCashExpense(
        company="cacao",
        petty_cash_id=ids["fund"],
        posting_date=HOY,
        concept="Gasto pendiente",
        expense_account_code="5201",
        amount=Decimal("100"),
        transaction_currency="NIO",
        docstatus=1,
    )
    database.session.add(expense)
    book_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    database.session.add(
        GLEntry(
            company="cacao",
            ledger_id=book_id,
            account_id=ids["account"],
            posting_date=HOY,
            debit=Decimal("0"),
            credit=Decimal("100"),
            debit_in_account_currency=Decimal("0"),
            credit_in_account_currency=Decimal("100"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id=f"EXP-{expense.id}",
        )
    )
    database.session.commit()
    _aprobar_arqueo(ids["fund"], Decimal("900"), ids["admin"])

    with pytest.raises(ValueError, match="gastos pendientes"):
        create_petty_cash_replenishment(
            company="cacao",
            petty_cash_id=ids["fund"],
            expense_ids=[],
            request_date=HOY,
            transaction_type="closing",
            actor_id=ids["admin"],
        )
    database.session.rollback()

    expense = database.session.get(PettyCashExpense, expense.id)
    expense.docstatus = 2
    database.session.commit()
    closing = create_petty_cash_replenishment(
        company="cacao",
        petty_cash_id=ids["fund"],
        expense_ids=[],
        request_date=HOY,
        transaction_type="closing",
        actor_id=ids["admin"],
    )

    assert closing.transaction_type == "closing"
    assert closing.status == "borrador"
    assert database.session.get(PettyCashReplenishment, closing.id) is not None
