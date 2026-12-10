# SPDX-License-Identifier: Apache-2.0

"""#2568: los formularios de edición S2P hidratan la moneda del borrador."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ImportLandedCost,
    PurchaseInvoice,
    PurchaseOrder,
    PurchaseQuotation,
    PurchaseReceipt,
    PurchaseRequest,
    SupplierQuotation,
    database,
)


@pytest.fixture
def purchase_drafts(app, entorno_contable):
    """Create editable purchase drafts using a non-functional transaction currency."""
    del entorno_contable
    suffix = uuid4().hex[:8]
    with app.app_context():
        invoice = PurchaseInvoice(
            company="cacao",
            posting_date=date(2026, 5, 15),
            transaction_currency="USD",
            docstatus=0,
            document_type="purchase_invoice",
            document_no=f"PI-{suffix}",
        )
        database.session.add(invoice)
        database.session.flush()
        documents = [
            PurchaseRequest(
                company="cacao",
                posting_date=date(2026, 5, 15),
                transaction_currency="USD",
                docstatus=0,
            ),
            PurchaseQuotation(
                company="cacao",
                posting_date=date(2026, 5, 15),
                transaction_currency="USD",
                docstatus=0,
            ),
            SupplierQuotation(
                company="cacao",
                posting_date=date(2026, 5, 15),
                transaction_currency="USD",
                docstatus=0,
            ),
            PurchaseOrder(
                company="cacao",
                posting_date=date(2026, 5, 15),
                transaction_currency="USD",
                docstatus=0,
            ),
            ImportLandedCost(
                company="cacao",
                posting_date=date(2026, 5, 15),
                transaction_currency="USD",
                docstatus=0,
                purchase_invoice_id=invoice.id,
                document_no=f"ILC-{suffix}",
            ),
        ]
        receipt = PurchaseReceipt(
            company="cacao",
            posting_date=date(2026, 5, 15),
            transaction_currency="USD",
            docstatus=0,
            supplier_id=None,
        )
        documents.append(receipt)
        database.session.add_all(documents)
        database.session.commit()
        return [document.id for document in documents]


@pytest.mark.parametrize(
    ("index", "endpoint", "currency_key"),
    [
        (0, "/buying/purchase-request/{id}/edit", "currency"),
        (1, "/buying/request-for-quotation/{id}/edit", "currency"),
        (2, "/buying/supplier-quotation/{id}/edit", "currency"),
        (3, "/buying/purchase-order/{id}/edit", "transaction_currency"),
        (4, "/buying/import-landed-cost/{id}/edit", "currency"),
        (5, "/buying/purchase-receipt/{id}/edit", "currency"),
    ],
)
def test_editar_borrador_de_compras_hidrata_su_moneda(
    app, authenticated_client, purchase_drafts, index, endpoint, currency_key
):
    """Cada formulario S2P que presenta moneda usa el valor guardado."""
    response = authenticated_client().get(endpoint.format(id=purchase_drafts[index]))

    assert response.status_code == 200
    assert f'"{currency_key}": "USD"' in response.get_data(as_text=True)
