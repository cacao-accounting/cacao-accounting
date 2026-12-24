# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2772: diferencia entre cargo reconocido y factura definitiva del ILC.

La diferencia negativa (factura definitiva menor al importe capitalizado)
se registra en resultado usando la cuenta de gasto del ítem de servicio, sin
modificar inventario, capas, stock_bin ni costo de ventas. La diferencia
positiva conserva el reparto inventario/COGS de #2805/#2780/#2827.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from test_import_landed_cost_invoice_flow_2686 import (
    _flujo_cierre_contabilizado,
    _pending_net,
)

from cacao_accounting.compras.landed_cost_closure import (
    cancel_charge_closure,
    post_charge_closure,
    prepare_charge_closure,
)
from cacao_accounting.database import (
    Accounts,
    GLEntry,
    ItemAccount,
    StockBin,
    StockLedgerEntry,
    User,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

CIERRE = date(2026, 5, 25)


def _net_by_book(voucher_id: str, account_id: str) -> dict[str, Decimal]:
    """Return debit-minus-credit for one account inside a voucher per book."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0))
        .where(GLEntry.voucher_id == voucher_id, GLEntry.account_id == account_id)
        .group_by(GLEntry.ledger_id)
    ).all()
    return {str(ledger_id): Decimal(str(amount)) for ledger_id, amount in rows}


def _closure_entries(voucher_id: str) -> list[GLEntry]:
    """Return all GL entries posted by one closure voucher."""
    return list(database.session.execute(select(GLEntry).filter_by(voucher_id=voucher_id)).scalars())


def _account_net_by_book(account_id: str) -> dict[str, Decimal]:
    """Return debit-minus-credit for one account across all its GL entries per book."""
    rows = database.session.execute(
        select(GLEntry.ledger_id, func.coalesce(func.sum(GLEntry.debit - GLEntry.credit), 0))
        .where(GLEntry.account_id == account_id)
        .group_by(GLEntry.ledger_id)
    ).all()
    return {str(ledger_id): Decimal(str(amount)) for ledger_id, amount in rows}


def _assert_balanced(entries: list[GLEntry]) -> None:
    """Assert debit equals credit for every ledger touched by a voucher."""
    totals: dict[str, tuple[Decimal, Decimal]] = {}
    for entry in entries:
        debit, credit = totals.get(str(entry.ledger_id), (Decimal("0"), Decimal("0")))
        totals[str(entry.ledger_id)] = (
            debit + Decimal(str(entry.debit or "0")),
            credit + Decimal(str(entry.credit or "0")),
        )
    assert totals
    assert all(debit == credit for debit, credit in totals.values())


def _stock_state(ids: dict[str, str]) -> tuple[Decimal, Decimal]:
    """Return quantity and value of the receipt warehouse bin."""
    row = database.session.execute(
        select(StockBin).filter_by(company="cacao", item_code=ids["item_code"], warehouse=ids["warehouse_code"])
    ).scalar_one()
    return Decimal(str(row.actual_qty)), Decimal(str(row.stock_value))


@pytest.mark.parametrize("sold_qty", [Decimal("0"), Decimal("4")])
@pytest.mark.parametrize("resolution", ["item_account", "default_expense"])
def test_diferencia_negativa_va_a_gasto_sin_tocar_inventario_ni_cogs(
    entorno_contable_aislado,
    sold_qty,
    resolution,
):
    """A lower final invoice credits the service expense account only."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("70"), sold_qty=sold_qty)
    with env.app.app_context():
        expected_expense_id = ids["expense_account_id"]
        if resolution == "item_account":
            override = Accounts(
                entity="cacao",
                code=f"CEX{uuid4().hex[:8].upper()}",
                name="Gasto del servicio de flete",
                classification="expense",
                account_type="expense",
                active=True,
                enabled=True,
                group=False,
            )
            database.session.add(override)
            database.session.flush()
            database.session.add(
                ItemAccount(
                    item_code=ids["service_code"],
                    company="cacao",
                    expense_account_id=override.id,
                )
            )
            expected_expense_id = str(override.id)
            database.session.commit()
        pending_before = _account_net_by_book(ids["pending_account_id"])
        assert pending_before and set(pending_before.values()) == {Decimal("-30")}
        stock_before = _stock_state(ids)

        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.invoiced_base_amount == Decimal("70")
        assert closure.adjustment_base_amount == Decimal("-30")
        post_charge_closure(closure)
        database.session.commit()

        entries = _closure_entries(closure.id)
        _assert_balanced(entries)
        assert set(_net_by_book(closure.id, expected_expense_id).values()) == {Decimal("-30")}
        if expected_expense_id != ids["expense_account_id"]:
            assert _net_by_book(closure.id, ids["expense_account_id"]) == {}
        assert _net_by_book(closure.id, ids["inventory_account_id"]) == {}
        assert _net_by_book(closure.id, ids["cogs_account_id"]) == {}
        assert set(_net_by_book(closure.id, ids["pending_account_id"]).values()) == {Decimal("30")}
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        assert _stock_state(ids) == stock_before
        assert database.session.execute(select(StockLedgerEntry).filter_by(voucher_id=closure.id)).scalars().all() == []


def test_diferencia_positiva_conserva_reparto_entre_inventario_y_cogs(entorno_contable_aislado):
    """A higher final invoice keeps the positive inventory/COGS split."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("150"), sold_qty=Decimal("4"))
    with env.app.app_context():
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.recognized_base_amount == Decimal("100")
        assert closure.invoiced_base_amount == Decimal("150")
        assert closure.adjustment_base_amount == Decimal("50")
        post_charge_closure(closure)
        database.session.commit()

        assert set(_net_by_book(closure.id, ids["inventory_account_id"]).values()) == {Decimal("30")}
        assert set(_net_by_book(closure.id, ids["cogs_account_id"]).values()) == {Decimal("20")}
        assert _net_by_book(closure.id, ids["expense_account_id"]) == {}
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")


def test_diferencia_cero_no_genera_asiento_de_cierre(entorno_contable_aislado):
    """When the final invoice matches the recognized amount no adjustment posts."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("100"))
    with env.app.app_context():
        stock_before = _stock_state(ids)
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        assert closure.adjustment_base_amount == Decimal("0")
        post_charge_closure(closure)
        database.session.commit()

        assert _closure_entries(closure.id) == []
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        assert _stock_state(ids) == stock_before


def test_falta_cuenta_de_gasto_rechaza_sin_efectos_parciales(entorno_contable_aislado):
    """A negative final-invoice difference cannot post without an expense account."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("70"))
    with env.app.app_context():
        from cacao_accounting.database import CompanyDefaultAccount

        defaults = database.session.execute(select(CompanyDefaultAccount).filter_by(company="cacao")).scalar_one()
        defaults.default_expense = None
        database.session.commit()
        stock_before = _stock_state(ids)
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        closure_id = closure.id

        with pytest.raises(ValueError, match="Falta la cuenta de gasto"):
            post_charge_closure(closure)
        database.session.rollback()

        assert database.session.get(type(closure), closure_id) is None
        assert database.session.execute(select(GLEntry).filter_by(voucher_id=closure_id)).scalars().all() == []
        assert set(_account_net_by_book(ids["pending_account_id"]).values()) == {Decimal("-30")}
        assert _stock_state(ids) == stock_before


def test_reversion_del_ajuste_negativo_restaura_gasto_y_puente(entorno_contable_aislado):
    """Cancelling a negative-difference closure reverses only its GL evidence."""
    env = entorno_contable_aislado
    ids = _flujo_cierre_contabilizado(env, invoice_amount=Decimal("70"))
    with env.app.app_context():
        actor = database.session.get(User, ids["actor_id"])
        stock_before = _stock_state(ids)
        closure = prepare_charge_closure(ids["charge_id"], CIERRE)
        post_charge_closure(closure)
        database.session.commit()
        original_ids = {entry.id for entry in _closure_entries(closure.id)}
        assert _pending_net(ids["pending_account_id"]) == Decimal("0")
        assert set(_net_by_book(closure.id, ids["expense_account_id"]).values()) == {Decimal("-30")}

        with audit_actor(actor.id, actor.name):
            cancel_charge_closure(
                closure,
                reason="Reversa de diferencia definitiva",
                cancellation_date=CIERRE,
                actor_user_id=actor.id,
            )
        database.session.commit()

        assert closure.docstatus == 2
        assert set(_account_net_by_book(ids["pending_account_id"]).values()) == {Decimal("-30")}
        assert set(_net_by_book(closure.id, ids["expense_account_id"]).values()) == {Decimal("0")}
        assert _stock_state(ids) == stock_before
        reversals = database.session.execute(select(GLEntry).where(GLEntry.reversal_of.in_(original_ids))).scalars().all()
        assert reversals and all(entry.is_reversal for entry in reversals)
        assert all(entry.posting_date == CIERRE for entry in reversals)
