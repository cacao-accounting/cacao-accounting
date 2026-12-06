# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1613: varias solicitudes de aprobación no rompen el estado documental."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import pytest

from cacao_accounting.database import ApprovalRequest, PurchaseOrder, SalesInvoice, User, database
from cacao_accounting.document_flow.status import calculate_document_status


@pytest.mark.parametrize(
    ("document_type", "document_class", "extra_fields"),
    [
        ("sales_invoice", SalesInvoice, {"document_type": "sales_invoice"}),
        ("purchase_order", PurchaseOrder, {"status": "open"}),
    ],
    ids=["factura-venta", "orden-compra"],
)
def test_estado_ignora_solicitud_rechazada_y_muestra_la_pendiente(app, document_type, document_class, extra_fields):
    """Un historial rechazado y una aprobación vigente conserva el estado observable."""
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        documento = document_class(
            company="cacao",
            posting_date=date(2026, 5, 15),
            docstatus=1,
            grand_total=Decimal("0"),
            **extra_fields,
        )
        database.session.add(documento)
        database.session.flush()
        database.session.add_all(
            [
                ApprovalRequest(
                    document_type=document_type,
                    document_id=documento.id,
                    company_id="cacao",
                    requested_by=admin.id,
                    current_level=1,
                    required_level=1,
                    status="Rejected",
                ),
                ApprovalRequest(
                    document_type=document_type,
                    document_id=documento.id,
                    company_id="cacao",
                    requested_by=admin.id,
                    current_level=1,
                    required_level=1,
                    status="Pending Approval",
                ),
            ]
        )
        database.session.flush()

        estado = calculate_document_status(document_type, documento)

        assert estado.code == "pending_approval"
        assert estado.label == "Pendiente de Aprobación"
        assert estado.tone == "orange"
