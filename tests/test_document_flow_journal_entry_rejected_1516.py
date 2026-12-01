# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1516: el flujo genérico rechaza `journal_entry` antes de persistir nada.

`ComprobanteContable` usa `entity`/`date` y sus líneas son GL; no puede crearse
con el constructor de documentos operativos. La API debe responder 400 y no
dejar cabecera, líneas ni relaciones parciales.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import (
    ComprobanteContable,
    ComprobanteContableDetalle,
    DocumentRelation,
    Party,
    SalesInvoice,
    SalesInvoiceItem,
    database,
)
from cacao_accounting.document_flow.service import DocumentFlowError, create_target_document

FECHA = date(2026, 10, 15)


def _payload(invoice_id: str = "origen-inexistente", item_id: str = "linea-inexistente") -> dict:
    """Carga con un destino contable y una línea fuente."""
    return {
        "target_document_type": "journal_entry",
        "company": "cacao",
        "posting_date": FECHA.isoformat(),
        "source_document_type": "sales_invoice",
        "source_document_id": invoice_id,
        "lines": [
            {
                "source_document_type": "sales_invoice",
                "source_document_id": invoice_id,
                "source_row_id": item_id,
                "qty": "1",
            }
        ],
    }


def _conteo_evidencia() -> tuple[int, int, int]:
    """Devuelve el número de comprobantes, líneas y relaciones persistentes."""
    headers = len(database.session.execute(database.select(ComprobanteContable.id)).scalars().all())
    lines = len(database.session.execute(database.select(ComprobanteContableDetalle.id)).scalars().all())
    relations = len(database.session.execute(database.select(DocumentRelation.id)).scalars().all())
    return headers, lines, relations


@pytest.fixture
def factura_con_linea(app, entorno_contable):
    """Crea una factura de venta con una línea real para pasar la guardia HTTP."""
    with app.app_context():
        customer = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        invoice = SalesInvoice(
            company="cacao",
            posting_date=FECHA,
            docstatus=1,
            document_no=f"FAC-1516-{uuid4().hex[:6]}",
            customer_id=customer.id,
            customer_name="Cliente Principal SA",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
            grand_total=Decimal("100"),
            total=Decimal("100"),
            outstanding_amount=Decimal("100"),
        )
        database.session.add(invoice)
        database.session.flush()
        item = SalesInvoiceItem(
            sales_invoice_id=invoice.id,
            item_code="ART01",
            qty=Decimal("1"),
            uom="UND",
            rate=Decimal("100"),
            amount=Decimal("100"),
        )
        database.session.add(item)
        database.session.commit()
        yield invoice.id, item.id


def test_servicio_rechaza_destino_contable_sin_persistir(app, entorno_contable):
    """El servicio falla cerrado aunque la línea fuente no exista."""
    with app.app_context():
        antes = _conteo_evidencia()
        with pytest.raises(DocumentFlowError) as captured:
            create_target_document(_payload())

        assert captured.value.status_code == 400
        assert _conteo_evidencia() == antes


def test_endpoint_devuelve_400_y_no_deja_evidencia_parcial(app, entorno_contable, authenticated_client, factura_con_linea):
    """#1516: la API no responde HTTP 500 ni inserta un comprobante huérfano."""
    invoice_id, item_id = factura_con_linea
    with app.app_context():
        antes = _conteo_evidencia()

    response = authenticated_client("admin").post("/api/document-flow/create-target", json=_payload(invoice_id, item_id))

    assert response.status_code == 400, response.get_data(as_text=True)
    with app.app_context():
        assert _conteo_evidencia() == antes
