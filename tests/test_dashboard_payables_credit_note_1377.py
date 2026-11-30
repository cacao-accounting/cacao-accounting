# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1377: el KPI por pagar incluye notas de credito abiertas."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.api.dashboard import get_purchases_data
from cacao_accounting.database import Entity, PurchaseInvoice, database


def _invoice(number: str, amount: str, *, is_return: bool) -> PurchaseInvoice:
    return PurchaseInvoice(
        company="cacao",
        posting_date=date(2026, 5, 15),
        docstatus=1,
        document_no=number,
        document_type="purchase_credit_note" if is_return else "purchase_invoice",
        is_return=is_return,
        transaction_currency="NIO",
        base_currency="NIO",
        exchange_rate=Decimal("1"),
        total=Decimal(amount),
        grand_total=Decimal(amount),
        base_total=Decimal(amount),
        base_grand_total=Decimal(amount),
        outstanding_amount=Decimal(amount),
        base_outstanding_amount=Decimal(amount),
    )


def test_kpi_por_pagar_netea_factura_y_nota_de_credito(entorno_contable):
    """Una nota de credito abierta de 20 reduce el saldo de una factura de 100."""
    with entorno_contable.app.app_context():
        if database.session.execute(database.select(Entity).filter_by(code="cacao")).scalar_one_or_none() is None:
            database.session.add(
                Entity(
                    code="cacao",
                    name="Cacao",
                    company_name="Cacao SA",
                    tax_id=f"J-{uuid4().hex[:6]}",
                    currency="NIO",
                    enabled=True,
                    status="default",
                )
            )
        suffix = uuid4().hex[:6]
        database.session.add_all(
            [
                _invoice(f"PI-{suffix}", "100", is_return=False),
                _invoice(f"CN-{suffix}", "20", is_return=True),
            ]
        )
        database.session.commit()

        dashboard = get_purchases_data("cacao", "NIO", None, None)

    assert Decimal(dashboard["kpis"]["outstanding"]["value"]) == Decimal("80")
