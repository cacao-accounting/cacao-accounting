# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2708: cada documento recibe solo su propio ajuste de revalorización."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.accounting_engine.document_builders import _revaluation_document_net
from cacao_accounting.database import (
    Accounts,
    Book,
    ExchangeRevaluation,
    ExchangeRevaluationItem,
    GLEntry,
    database,
)

FECHA = date(2026, 12, 21)


def test_revalorizacion_se_atribuye_por_documento(entorno_contable_aislado):
    """Dos facturas del mismo tercero y corrida no comparten su diferencia."""
    del entorno_contable_aislado
    party_account = database.session.execute(select(Accounts).filter_by(entity="cacao", code="2101")).scalar_one()
    ledger_id = database.session.execute(select(Book.id).filter_by(is_primary=True)).scalar_one()
    run = ExchangeRevaluation(company="cacao", status="posted", docstatus=1, run_date=FECHA)
    database.session.add(run)
    database.session.flush()
    expected: dict[str, Decimal] = {}
    for document_id, difference in (("PI-2708-A", Decimal("100")), ("PI-2708-B", Decimal("80"))):
        entry = GLEntry(
            company="cacao",
            ledger_id=ledger_id,
            account_id=party_account.id,
            posting_date=FECHA,
            debit=difference,
            credit=Decimal("0"),
            debit_in_account_currency=difference,
            credit_in_account_currency=Decimal("0"),
            account_currency="NIO",
            company_currency="NIO",
            voucher_type="exchange_revaluation",
            voucher_id=run.id,
        )
        database.session.add(entry)
        database.session.flush()
        database.session.add(
            ExchangeRevaluationItem(
                revaluation_id=run.id,
                reference_type="purchase_invoice",
                reference_id=document_id,
                source_document_type="purchase_invoice",
                source_document_id=document_id,
                account_id=party_account.id,
                ledger_id=ledger_id,
                journal_line_id=entry.id,
                difference_amount=difference,
            )
        )
        expected[document_id] = difference
    database.session.commit()

    for document_id, difference in expected.items():
        assert (
            _revaluation_document_net(
                company="cacao",
                document_type="purchase_invoice",
                document_id=document_id,
                ledger_id=ledger_id,
                party_account_id=party_account.id,
            )
            == difference
        )
