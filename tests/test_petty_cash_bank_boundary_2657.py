# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2657: petty-cash opening and closing use reportable bank transactions."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask_login import login_user
from sqlalchemy import select

from cacao_accounting.bancos.services import (
    create_petty_cash_reconciliation,
    create_petty_cash_replenishment,
    petty_cash_ledger_balance,
    reconcile_petty_cash,
    replenish_petty_cash,
)
from cacao_accounting.database import (
    Accounts,
    Bank,
    BankAccount,
    GLEntry,
    PaymentEntry,
    PettyCashAccount,
    PettyCashReplenishment,
    User,
    database,
)
from cacao_accounting.reportes.services import BankingFilters, get_bank_balance_summary, get_bank_movement_detail

MOVEMENT_DATE = date(2026, 5, 15)


def _create_fund_and_bank() -> dict[str, str]:
    """Build a NIO petty-cash fund and bank account for an opening/closing cycle."""
    suffix = uuid4().hex[:8]
    fund_gl = Accounts(
        entity="cacao",
        code=f"PC-2657-{suffix}",
        name="Caja chica para movimientos bancarios",
        account_type="petty_cash",
        currency="NIO",
        active=True,
        enabled=True,
        group=False,
    )
    database.session.add(fund_gl)
    database.session.flush()
    fund = PettyCashAccount(
        company="cacao",
        account_id=fund_gl.id,
        name=f"Caja chica 2657 {suffix}",
        currency="NIO",
        float_amount=Decimal("500"),
        is_active=True,
    )
    bank_gl = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1102")).scalar_one()
    bank = Bank(name=f"Banco caja 2657 {suffix}", is_active=True)
    database.session.add_all([fund, bank])
    database.session.flush()
    bank_account = BankAccount(
        company="cacao",
        bank_id=bank.id,
        account_name=f"Cuenta caja 2657 {suffix}",
        account_no=f"PC2657-{suffix}",
        currency="NIO",
        gl_account_id=bank_gl.id,
        is_active=True,
    )
    database.session.add(bank_account)
    admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    database.session.commit()
    return {
        "fund_id": str(fund.id),
        "fund_gl_id": str(fund_gl.id),
        "bank_id": str(bank_account.id),
        "bank_gl_id": str(bank_gl.id),
        "bank_account_no": str(bank_account.account_no),
        "admin_id": str(admin.id),
    }


def _approve_movement(movement: PettyCashReplenishment) -> None:
    """Set up an approved request; authorization policy is covered by its own tests."""
    movement.status = "aprobado"
    movement.docstatus = 1
    database.session.commit()


def test_apertura_y_cierre_concilian_el_fondo_con_los_reportes_bancarios(entorno_contable_aislado):
    """Opening debits bank, closing returns counted cash, and both appear in reports."""
    app = entorno_contable_aislado.app
    with app.app_context():
        ids = _create_fund_and_bank()
        opening = create_petty_cash_replenishment(
            company="cacao",
            petty_cash_id=ids["fund_id"],
            expense_ids=[],
            request_date=MOVEMENT_DATE,
            transaction_type="opening",
            actor_id=ids["admin_id"],
        )
        assert opening.amount == Decimal("500")
        _approve_movement(opening)
        opening_id = str(opening.id)

    with app.test_request_context("/"):
        admin = database.session.get(User, ids["admin_id"])
        assert admin is not None
        login_user(admin)
        with app.app_context():
            opening = database.session.get(PettyCashReplenishment, opening_id)
            assert opening is not None
            replenish_petty_cash(opening, bank_account_id=ids["bank_id"], actor_id=ids["admin_id"])
            opening_payment = database.session.get(PaymentEntry, opening.bank_debit_note_id)
            fund = database.session.get(PettyCashAccount, ids["fund_id"])
            assert opening_payment is not None and opening_payment.payment_type == "debit_note"
            assert opening_payment.paid_to_account_id == ids["fund_gl_id"]
            assert fund is not None and petty_cash_ledger_balance(fund) == Decimal("500")
            with pytest.raises(ValueError, match="apertura vigente"):
                create_petty_cash_replenishment(
                    company="cacao",
                    petty_cash_id=ids["fund_id"],
                    expense_ids=[],
                    request_date=MOVEMENT_DATE,
                    transaction_type="opening",
                )
            database.session.rollback()

            reconciliation = create_petty_cash_reconciliation(
                company="cacao",
                petty_cash_id=ids["fund_id"],
                reconciliation_date=MOVEMENT_DATE,
                counted_cash=Decimal("500"),
            )
            confirmed = reconcile_petty_cash(reconciliation, actor_id=ids["admin_id"])
            assert confirmed.status == "conciliado" and confirmed.difference == Decimal("0E-8")

            closing = create_petty_cash_replenishment(
                company="cacao",
                petty_cash_id=ids["fund_id"],
                expense_ids=[],
                request_date=MOVEMENT_DATE,
                transaction_type="closing",
                actor_id=ids["admin_id"],
            )
            assert closing.amount == Decimal("500")
            _approve_movement(closing)
            closing = database.session.get(PettyCashReplenishment, closing.id)
            assert closing is not None
            replenish_petty_cash(closing, bank_account_id=ids["bank_id"], actor_id=ids["admin_id"])
            closing_payment = database.session.get(PaymentEntry, closing.bank_debit_note_id)
            fund = database.session.get(PettyCashAccount, ids["fund_id"])
            assert closing_payment is not None and closing_payment.payment_type == "credit_note"
            assert closing_payment.paid_from_account_id == ids["fund_gl_id"]
            assert fund is not None and fund.is_active is False
            assert petty_cash_ledger_balance(fund) == Decimal("0")
            with pytest.raises(ValueError, match="activa"):
                create_petty_cash_replenishment(
                    company="cacao",
                    petty_cash_id=ids["fund_id"],
                    expense_ids=[],
                    request_date=MOVEMENT_DATE,
                    transaction_type="closing",
                )
            database.session.rollback()

            bank_rows = (
                database.session.execute(
                    select(GLEntry).where(
                        GLEntry.account_id == ids["bank_gl_id"],
                        GLEntry.voucher_id.in_((opening_payment.id, closing_payment.id)),
                        GLEntry.is_cancelled.is_(False),
                        GLEntry.is_reversal.is_(False),
                    )
                )
                .scalars()
                .all()
            )
            assert sum((row.debit - row.credit for row in bank_rows), Decimal("0")) == Decimal("0")

            summary = get_bank_balance_summary(BankingFilters(company="cacao", bank_account_id=ids["bank_id"]))
            movement = get_bank_movement_detail(
                BankingFilters(
                    company="cacao",
                    bank_account_id=ids["bank_id"],
                    date_from=MOVEMENT_DATE,
                    date_to=MOVEMENT_DATE,
                )
            )
            summary_row = next(row for row in summary.rows if row.values["account_no"] == ids["bank_account_no"])
            boundary_rows = {
                row.values["payment_type"]: (row.values["incoming_amount"], row.values["outgoing_amount"])
                for row in movement.rows
                if row.values["payment_type"] in {"debit_note", "credit_note"}
            }

    assert summary_row.values["payments_amount"] == Decimal("500")
    assert summary_row.values["receipts_amount"] == Decimal("500")
    assert boundary_rows == {
        "debit_note": (Decimal("0"), Decimal("500")),
        "credit_note": (Decimal("500"), Decimal("0")),
    }


@pytest.mark.parametrize("transaction_type", ["opening", "closing"])
def test_movimiento_de_frontera_requiere_tipo_conocido_y_fondo_conciliable(entorno_contable_aislado, transaction_type):
    """An opening needs a positive authorized float; a closing needs a current reconciliation."""
    with entorno_contable_aislado.app.app_context():
        ids = _create_fund_and_bank()
        fund = database.session.get(PettyCashAccount, ids["fund_id"])
        assert fund is not None
        if transaction_type == "opening":
            fund.float_amount = Decimal("0")
            database.session.commit()
        expected_error = "mayor a cero" if transaction_type == "opening" else "conciliación aprobada"
        with pytest.raises(ValueError, match=expected_error):
            create_petty_cash_replenishment(
                company="cacao",
                petty_cash_id=ids["fund_id"],
                expense_ids=[],
                request_date=MOVEMENT_DATE,
                transaction_type=transaction_type,
            )


def test_apertura_rechaza_un_tipo_de_transaccion_desconocido(entorno_contable_aislado):
    """Unknown transaction kinds are rejected before persisting a request."""
    with entorno_contable_aislado.app.app_context():
        ids = _create_fund_and_bank()
        before = database.session.scalar(select(database.func.count(PettyCashReplenishment.id)))
        with pytest.raises(ValueError, match="tipo de transacción"):
            create_petty_cash_replenishment(
                company="cacao",
                petty_cash_id=ids["fund_id"],
                expense_ids=[],
                request_date=MOVEMENT_DATE,
                transaction_type="unknown",
            )
        after = database.session.scalar(select(database.func.count(PettyCashReplenishment.id)))
        assert after == before
