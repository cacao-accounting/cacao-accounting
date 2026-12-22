# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2701: el posting retroactivo no reescribe el kardex.

El sistema es append-only y no recalcula costos de movimientos ya
publicados: un movimiento con fecha anterior a otro ya contabilizado se
rechaza íntegro. La historia se congela cerrando el período contable.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.approval_engine import approved_execution
from cacao_accounting.contabilidad.posting_service import PostingError, post_stock_entry
from cacao_accounting.database import (
    Accounts,
    GLEntry,
    StockBin,
    StockEntry,
    StockEntryItem,
    StockLedgerEntry,
    User,
    WarehouseCompanyAccount,
    database,
)
from cacao_accounting.internal_control_service import audit_actor

BODEGA = "BOD01"


def _post_stock_entry(adjustment_account_id: str, purpose: str, posting_date: date, qty: Decimal, rate: Decimal) -> str:
    """Contabiliza una entrada de almacén simple sobre la bodega del escenario."""
    actor = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
    entry = StockEntry(
        company="cacao",
        posting_date=posting_date,
        docstatus=1,
        purpose=purpose,
        to_warehouse=BODEGA if purpose == "material_receipt" else None,
        from_warehouse=BODEGA if purpose == "material_issue" else None,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        adjustment_account_id=adjustment_account_id,
    )
    database.session.add(entry)
    database.session.flush()
    database.session.add(
        StockEntryItem(
            stock_entry_id=entry.id,
            item_code="ART01",
            qty=qty,
            qty_in_base_uom=qty,
            uom="UND",
            target_warehouse=BODEGA if purpose == "material_receipt" else None,
            source_warehouse=BODEGA if purpose == "material_issue" else None,
            basic_rate=rate,
            amount=qty * rate,
        )
    )
    database.session.flush()
    with audit_actor(actor.id, actor.name), approved_execution(entry, actor.id):
        post_stock_entry(entry)
    database.session.commit()
    return str(entry.id)


def _adjustment_account_id() -> str:
    """Cuenta de contrapartida del ajuste, creando el vínculo de bodega si falta."""
    inventory = database.session.execute(select(Accounts.id).filter_by(entity="cacao", code="1109")).scalar_one()
    link = database.session.execute(
        select(WarehouseCompanyAccount).filter_by(company="cacao", warehouse_code=BODEGA)
    ).scalar_one_or_none()
    if link is None:
        database.session.add(
            WarehouseCompanyAccount(company="cacao", warehouse_code=BODEGA, inventory_account_id=inventory, is_active=True)
        )
    elif link.inventory_account_id != inventory:
        link.inventory_account_id = inventory
        link.is_active = True
    database.session.commit()
    return database.session.execute(select(Accounts.id).filter_by(entity="cacao", account_type="expense")).scalars().first()


def _bin_state() -> tuple:
    return database.session.execute(
        select(StockBin.actual_qty, StockBin.stock_value).filter_by(company="cacao", item_code="ART01", warehouse=BODEGA)
    ).one()


@pytest.mark.parametrize("environment_fixture", ["entorno_contable_aislado", "entorno_contable_postgresql"])
def test_rechaza_movimiento_anterior_a_uno_contabilizado(request, environment_fixture):
    """Una entrada del día 2 tras una salida del día 3 se rechaza sin efectos."""
    env = request.getfixturevalue(environment_fixture)
    with env.app.app_context():
        adjustment = _adjustment_account_id()
        _post_stock_entry(adjustment, "material_receipt", date(2026, 5, 10), Decimal("10"), Decimal("10"))
        _post_stock_entry(adjustment, "material_issue", date(2026, 5, 12), Decimal("5"), Decimal("10"))
        bin_before = _bin_state()
        sle_count_before = len(database.session.execute(select(StockLedgerEntry.id)).scalars().all())

        with pytest.raises(PostingError, match="fecha anterior a movimientos ya"):
            _post_stock_entry(adjustment, "material_receipt", date(2026, 5, 11), Decimal("5"), Decimal("20"))
        database.session.rollback()

        assert _bin_state() == bin_before
        assert len(database.session.execute(select(StockLedgerEntry.id)).scalars().all()) == sle_count_before
        assert (
            database.session.execute(select(GLEntry.id).where(GLEntry.posting_date == date(2026, 5, 11))).scalars().all() == []
        )


@pytest.mark.parametrize("environment_fixture", ["entorno_contable_aislado", "entorno_contable_postgresql"])
def test_permite_movimiento_en_la_fecha_vigente_o_posterior(request, environment_fixture):
    """La misma entrada con fecha igual o posterior sí se contabiliza."""
    env = request.getfixturevalue(environment_fixture)
    with env.app.app_context():
        adjustment = _adjustment_account_id()
        _post_stock_entry(adjustment, "material_receipt", date(2026, 5, 10), Decimal("10"), Decimal("10"))
        _post_stock_entry(adjustment, "material_issue", date(2026, 5, 12), Decimal("5"), Decimal("10"))
        entry_id = _post_stock_entry(adjustment, "material_receipt", date(2026, 5, 12), Decimal("5"), Decimal("20"))

        movements = (
            database.session.execute(select(StockLedgerEntry.qty_change).where(StockLedgerEntry.voucher_id == entry_id))
            .scalars()
            .all()
        )
        assert movements == [Decimal("5")]
