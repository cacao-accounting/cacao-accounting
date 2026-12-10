# SPDX-License-Identifier: Apache-2.0

"""#2568: los formularios de ediciÃ³n hidratan la moneda del borrador."""

from __future__ import annotations

from datetime import date

import pytest

from cacao_accounting.database import (
    DeliveryNote,
    SalesInvoice,
    SalesOrder,
    SalesQuotation,
    SalesRequest,
    database,
)


@pytest.mark.parametrize(
    ("model", "endpoint"),
    [
        (SalesRequest, "/sales/sales-request/{id}/edit"),
        (SalesOrder, "/sales/sales-order/{id}/edit"),
        (SalesQuotation, "/sales/sales-quotation/{id}/edit"),
        (DeliveryNote, "/sales/delivery-note/{id}/edit"),
        (SalesInvoice, "/sales/sales-invoice/{id}/edit"),
    ],
)
def test_editar_borrador_de_ventas_hidrata_su_moneda(app, entorno_contable, authenticated_client, model, endpoint):
    """Cada formulario O2C muestra la moneda persistida sin requerir interacciÃ³n."""
    del entorno_contable
    with app.app_context():
        documento = model(
            company="cacao",
            posting_date=date(2026, 5, 15),
            transaction_currency="USD",
            docstatus=0,
        )
        if model is SalesInvoice:
            documento.document_type = "sales_invoice"
        database.session.add(documento)
        database.session.commit()
        document_id = documento.id

    response = authenticated_client().get(endpoint.format(id=document_id))

    assert response.status_code == 200
    assert '"currency": "USD"' in response.get_data(as_text=True)
