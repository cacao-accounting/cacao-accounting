# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2726: desglose de denominaciones en el arqueo de caja chica."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from cacao_accounting.bancos.services import (
    create_petty_cash_reconciliation,
    update_petty_cash_reconciliation,
)
from cacao_accounting.database import (
    Accounts,
    Book,
    GLEntry,
    PettyCashAccount,
    PettyCashReconciliation,
    PettyCashReconciliationDenomination,
    database,
)

FECHA = date(2026, 5, 15)


def _fondo() -> dict[str, str]:
    """Fondo NIO con saldo GL de 1.000."""
    suffix = uuid4().hex[:8]
    account = Accounts(
        entity="cacao",
        code=f"PC-DEN-{suffix}",
        name="Caja denominaciones",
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
        name=f"Fondo denominaciones {suffix}",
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
            posting_date=FECHA,
            debit=Decimal("1000"),
            credit=Decimal("0"),
            debit_in_account_currency=Decimal("1000"),
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="journal_entry",
            voucher_id=f"FUND-{suffix}",
        )
    )
    database.session.commit()
    return {"fund": fund.id}


def test_desglose_suma_el_efectivo_contado_y_se_reemplaza(entorno_contable_aislado):
    """500×1 + 200×2 + 100×1 = 1.000 y la edición reemplaza el detalle."""
    del entorno_contable_aislado
    ids = _fondo()

    reconciliation = create_petty_cash_reconciliation(
        company="cacao",
        petty_cash_id=ids["fund"],
        reconciliation_date=FECHA,
        counted_cash=Decimal("1000"),
        denominations=[(Decimal("500"), 1), (Decimal("200"), 2), (Decimal("100"), 1)],
    )

    rows = (
        database.session.execute(select(PettyCashReconciliationDenomination).filter_by(reconciliation_id=reconciliation.id))
        .scalars()
        .all()
    )
    assert {(row.denomination, row.quantity, row.amount) for row in rows} == {
        (Decimal("500.00000000"), 1, Decimal("500.00000000")),
        (Decimal("200.00000000"), 2, Decimal("400.00000000")),
        (Decimal("100.00000000"), 1, Decimal("100.00000000")),
    }

    update_petty_cash_reconciliation(
        reconciliation=database.session.get(PettyCashReconciliation, reconciliation.id),
        reconciliation_date=FECHA,
        counted_cash=Decimal("1000"),
        denominations=[(Decimal("1000"), 1)],
    )

    rows = (
        database.session.execute(select(PettyCashReconciliationDenomination).filter_by(reconciliation_id=reconciliation.id))
        .scalars()
        .all()
    )
    assert [(row.denomination, row.quantity) for row in rows] == [(Decimal("1000.00000000"), 1)]


def test_desglose_que_no_suma_el_contado_se_rechaza(entorno_contable_aislado):
    """Un desglose inconsistente no crea la conciliación."""
    del entorno_contable_aislado
    ids = _fondo()

    with pytest.raises(ValueError, match="sumar el efectivo contado"):
        create_petty_cash_reconciliation(
            company="cacao",
            petty_cash_id=ids["fund"],
            reconciliation_date=FECHA,
            counted_cash=Decimal("1000"),
            denominations=[(Decimal("500"), 1)],
        )

    assert database.session.execute(select(PettyCashReconciliation.id)).scalars().all() == []
