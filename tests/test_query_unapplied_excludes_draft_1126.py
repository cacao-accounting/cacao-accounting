# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1126: payments.get_unapplied no presenta borradores como saldo disponible."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cacao_accounting.database import PaymentEntry, database
from cacao_accounting.query_tools.context import QueryContext
from cacao_accounting.query_tools.handlers.operational import get_unapplied_payments


def test_borrador_de_pago_no_aparece_como_no_aplicado(entorno_contable):
    """Solo el pago contabilizado con saldo abierto entra en el resultado."""
    app = entorno_contable.app
    suffix = uuid4().hex[:8]
    with app.app_context():
        database.session.add_all(
            [
                PaymentEntry(
                    company="cacao",
                    payment_type="pay",
                    posting_date=date(2026, 5, 15),
                    docstatus=0,
                    paid_amount=Decimal("100"),
                    currency="NIO",
                    document_no=f"DRAFT-{suffix}",
                ),
                PaymentEntry(
                    company="cacao",
                    payment_type="pay",
                    posting_date=date(2026, 5, 15),
                    docstatus=1,
                    paid_amount=Decimal("200"),
                    currency="NIO",
                    document_no=f"POSTED-{suffix}",
                ),
            ]
        )
        database.session.commit()

        result = get_unapplied_payments.handler(
            context=QueryContext(
                user_id="service",
                company_ids=["cacao"],
                permissions={"banking.reports.read"},
                is_service_principal=True,
            ),
            company_id="cacao",
        )

    numbers = {item["document_no"] for item in result["items"]}
    assert f"POSTED-{suffix}" in numbers
    assert f"DRAFT-{suffix}" not in numbers
    assert result["provenance"]["completeness"]["total_items"] == 1
