# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1250: el EFE señala cuentas con saldo inicial sin clasificar."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import (
    Accounts,
    Book,
    CashFlowAccountMapping,
    GLEntry,
    database,
)
from cacao_accounting.reportes.cash_flow import get_cash_flow_configuration_status


def test_cuenta_con_saldo_inicial_sin_movimiento_queda_pendiente(entorno_contable_aislado):
    """Una cuenta con apertura 100 y sin movimiento en la ventana no pasa desapercibida."""
    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:6]
        book = database.session.execute(database.select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        cash = Accounts(
            entity="cacao",
            code=f"1101{suffix[:2]}",
            name="Caja mapeada",
            group=False,
            active=True,
            enabled=True,
            classification="asset",
            account_type="cash",
        )
        opening = Accounts(
            entity="cacao",
            code=f"1102{suffix[:2]}",
            name="Banco sin clasificar",
            group=False,
            active=True,
            enabled=True,
            classification="asset",
            account_type="bank",
        )
        database.session.add_all([cash, opening])
        database.session.flush()
        database.session.add(CashFlowAccountMapping(company="cacao", account_id=cash.id, flow_section="cash"))
        database.session.add(
            GLEntry(
                company="cacao",
                ledger_id=book.id,
                account_id=opening.id,
                posting_date=date(2026, 4, 15),
                debit=Decimal("100"),
                credit=Decimal("0"),
                account_currency="NIO",
                company_currency="NIO",
                voucher_type="journal_entry",
                voucher_id="OPENING-1250",
            )
        )
        database.session.commit()

        status = get_cash_flow_configuration_status(
            "cacao",
            None,
            "P2026-05",
        )

    assert status.has_cash_accounts is True
    assert any(item["id"] == opening.id for item in status.pending_accounts)


def test_cuenta_cuya_ventana_cancela_la_apertura_sigue_pendiente(entorno_contable_aislado):
    """Un movimiento de ventana que deja cierre cero no oculta la cuenta sin mapeo."""
    with entorno_contable_aislado.app.app_context():
        suffix = uuid4().hex[:6]
        book = database.session.execute(database.select(Book).filter_by(code="DEFAULT_BOOK")).scalar_one()
        cash = Accounts(
            entity="cacao",
            code=f"1201{suffix[:2]}",
            name="Caja mapeada 2413",
            group=False,
            active=True,
            enabled=True,
            classification="asset",
            account_type="cash",
        )
        unmapped = Accounts(
            entity="cacao",
            code=f"1202{suffix[:2]}",
            name="Cuenta con cierre cero",
            group=False,
            active=True,
            enabled=True,
            classification="asset",
            account_type="bank",
        )
        database.session.add_all([cash, unmapped])
        database.session.flush()
        database.session.add(CashFlowAccountMapping(company="cacao", account_id=cash.id, flow_section="cash"))
        database.session.add_all(
            [
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=unmapped.id,
                    posting_date=date(2026, 4, 15),
                    debit=Decimal("100"),
                    credit=Decimal("0"),
                    account_currency="NIO",
                    company_currency="NIO",
                    voucher_type="journal_entry",
                    voucher_id="OPENING-2413",
                ),
                GLEntry(
                    company="cacao",
                    ledger_id=book.id,
                    account_id=unmapped.id,
                    posting_date=date(2026, 5, 10),
                    debit=Decimal("0"),
                    credit=Decimal("100"),
                    account_currency="NIO",
                    company_currency="NIO",
                    voucher_type="journal_entry",
                    voucher_id="WINDOW-2413",
                ),
            ]
        )
        database.session.commit()

        status = get_cash_flow_configuration_status("cacao", None, "P2026-05")

    assert status.has_cash_accounts is True
    assert any(item["id"] == unmapped.id for item in status.pending_accounts)
