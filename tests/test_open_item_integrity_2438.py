# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2438: el saldo original de una partida abierta es evidencia inmutable."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from cacao_accounting.database import ARAPOpenItem, Accounts, Party, database


def _open_item() -> ARAPOpenItem:
    """Crea una partida abierta con saldo original persistido."""
    account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="1105")).scalar_one()
    party = database.session.execute(select(Party).filter_by(code="PRV001")).scalar_one()
    item = ARAPOpenItem(
        company="cacao",
        ledger_type="AP",
        party_type="supplier",
        party_id=party.id,
        account_id=account.id,
        document_type="purchase_invoice",
        document_id="DOC-2438-OPEN",
        document_no="PI-2438-OPEN",
        economic_line_id="LINE-2438-OPEN",
        posting_date=date(2026, 5, 15),
        currency="NIO",
        original_amount=Decimal("100.00"),
        unallocated_amount=Decimal("100.00"),
        direction="credit",
        status="open",
    )
    database.session.add(item)
    database.session.commit()
    return item


def test_open_item_original_amount_rejects_orm_rewrite(entorno_contable_aislado):
    """Un cambio ORM del saldo original no puede quedar persistido."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        item = _open_item()
        item.original_amount = Decimal("90.00")
        with pytest.raises(ValueError, match="inmutable"):
            database.session.commit()
        database.session.rollback()

        persisted = database.session.get(ARAPOpenItem, item.id)
        assert persisted is not None
        assert persisted.original_amount == Decimal("100.00")


def test_open_item_original_amount_rejects_core_rewrite(entorno_contable_aislado):
    """El camino Core tampoco puede reescribir el saldo original."""
    app = entorno_contable_aislado.app
    app.config["INTERNAL_CONTROLS_ENFORCE"] = True
    with app.app_context():
        item = _open_item()
        with pytest.raises(ValueError, match="inmutable"):
            database.session.execute(
                update(ARAPOpenItem).where(ARAPOpenItem.id == item.id).values(original_amount=Decimal("90.00"))
            )
            database.session.commit()
        database.session.rollback()

        persisted = database.session.get(ARAPOpenItem, item.id)
        assert persisted is not None
        assert persisted.original_amount == Decimal("100.00")
