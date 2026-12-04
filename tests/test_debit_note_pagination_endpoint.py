# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2050: las notas de débito paginan sobre su propio listado."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from uuid import uuid4

import pytest

from cacao_accounting.database import ApprovalRequest, SalesInvoice, database

pytestmark = pytest.mark.usefixtures("entorno_contable")


def test_lista_de_nota_debito_conserva_paginacion_y_estado(app, authenticated_client, reference_users):
    """La lista conserva endpoint y calcula la aprobación usando su subtipo."""
    suffix = uuid4().hex[:8]
    document_prefix = f"ND-2050-{suffix}"
    with app.app_context():
        for indice in range(11):
            invoice = SalesInvoice(
                company="cacao",
                document_type="sales_debit_note",
                document_no=f"{document_prefix}-{indice}",
                posting_date=date(2026, 5, 15),
                customer_name="Cliente",
                transaction_currency="NIO",
                grand_total=Decimal("10"),
                total=Decimal("10"),
                outstanding_amount=Decimal("10"),
            )
            database.session.add(invoice)
            database.session.flush()
            database.session.add(
                ApprovalRequest(
                    document_type="sales_debit_note",
                    document_id=invoice.id,
                    company_id="cacao",
                    requested_by=reference_users["admin"].id,
                    status="Pending Approval",
                )
            )
        database.session.commit()

    client = authenticated_client("admin")
    first_page = client.get("/sales/sales-invoice/debit-note/list")
    html = first_page.get_data(as_text=True).replace("&amp;", "&")

    assert first_page.status_code == 200
    assert "/sales/sales-invoice/debit-note/list?page=2" in html
    assert "/sales/sales-invoice/return/list" not in html
    assert any(
        re.search(
            rf"{re.escape(document_prefix)}-{indice}(?:(?!</tr>).)*Pendiente de Aprobación(?:(?!</tr>).)*</tr>",
            html,
            re.DOTALL,
        )
        for indice in range(11)
    )

    second_page = client.get("/sales/sales-invoice/debit-note/list?page=2")
    second_page_html = second_page.get_data(as_text=True)
    assert second_page.status_code == 200
    assert any(
        re.search(
            rf"{re.escape(document_prefix)}-{indice}(?:(?!</tr>).)*Pendiente de Aprobación(?:(?!</tr>).)*</tr>",
            second_page_html,
            re.DOTALL,
        )
        for indice in range(11)
    )
