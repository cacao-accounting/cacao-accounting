# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1614: el saldo AR/AP respeta el corte histórico del documento."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from cacao_accounting.document_flow.payment import compute_outstanding_amount


def test_documento_posterior_al_corte_no_aporta_saldo(app):
    """Una factura futura no existe para un corte anterior a su fecha."""
    documento = SimpleNamespace(
        id=str(uuid4()),
        company="cacao",
        document_type="sales_invoice",
        posting_date=date(2026, 12, 1),
        grand_total=Decimal("100"),
        outstanding_amount=Decimal("100"),
        base_grand_total=Decimal("100"),
        base_outstanding_amount=Decimal("100"),
        is_return=False,
    )

    with app.app_context():
        assert compute_outstanding_amount(documento, as_of_date=date(2026, 11, 1)) == Decimal("0")
        assert compute_outstanding_amount(documento, as_of_date=date(2026, 12, 1)) == Decimal("100.0000")
        assert compute_outstanding_amount(documento, as_of_date=date(2027, 1, 1)) == Decimal("100.0000")


def test_documento_futuro_con_movimientos_no_aporta_al_corte(app, entorno_contable):
    """Un opening/allocation futuro tampoco aporta saldo a un corte anterior."""
    del entorno_contable
    from cacao_accounting.database import ARAPLedgerEntry, Party, database

    document_id = str(uuid4())
    with app.app_context():
        party = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        database.session.add_all(
            [
                ARAPLedgerEntry(
                    company="cacao",
                    ledger_type="AR",
                    party_type="customer",
                    party_id=party.id,
                    document_type="sales_invoice",
                    document_id=document_id,
                    posting_date=date(2026, 12, 1),
                    event_type="opening",
                    currency="NIO",
                    document_amount=Decimal("100"),
                ),
                ARAPLedgerEntry(
                    company="cacao",
                    ledger_type="AR",
                    party_type="customer",
                    party_id=party.id,
                    document_type="sales_invoice",
                    document_id=document_id,
                    posting_date=date(2026, 12, 15),
                    event_type="allocation",
                    currency="NIO",
                    document_amount=Decimal("-30"),
                ),
            ]
        )
        database.session.commit()
        documento = SimpleNamespace(
            id=document_id,
            company="cacao",
            document_type="sales_invoice",
            posting_date=date(2026, 12, 1),
            grand_total=Decimal("100"),
            outstanding_amount=Decimal("100"),
            base_grand_total=Decimal("100"),
            base_outstanding_amount=Decimal("100"),
            is_return=False,
        )

        assert compute_outstanding_amount(documento, as_of_date=date(2026, 11, 1)) == Decimal("0")
        assert compute_outstanding_amount(documento, as_of_date=date(2026, 12, 1)) == Decimal("100.0000")
        assert compute_outstanding_amount(documento, as_of_date=date(2026, 12, 20)) == Decimal("70.0000")
