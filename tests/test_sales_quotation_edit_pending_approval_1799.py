# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1799: una cotización con aprobación pendiente no puede editarse.

La ruta de edición de cotización era la única del flujo O2C que omitía
``ApprovalEngine.ensure_document_editable()``: el documento cambiaba y la
solicitud conservaba la huella anterior, dejando el ciclo atascado.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from cacao_accounting.database import ApprovalRequest, Party, SalesQuotation, User, database

FECHA = date(2026, 5, 20)


def _cotizacion(app) -> str:
    """Crea una cotización en borrador de la compañía sembrada."""
    with app.app_context():
        sufijo = uuid4().hex[:6].upper()
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        cotizacion = SalesQuotation(
            company="cacao",
            document_no=f"COT-1799-{sufijo}",
            customer_id=str(cliente.id),
            customer_name=cliente.name,
            posting_date=FECHA,
            docstatus=0,
            remarks="Original",
            transaction_currency="NIO",
            base_currency="NIO",
            exchange_rate=Decimal("1"),
        )
        database.session.add(cotizacion)
        database.session.commit()
        return cotizacion.id


def _solicitud(app, quotation_id: str, status: str) -> None:
    """Registra una solicitud vigente para la cotización."""
    with app.app_context():
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        database.session.add(
            ApprovalRequest(
                document_type="sales_quotation" if status == "Pending Approval" else "cancel_sales_quotation",
                document_id=quotation_id,
                company_id="cacao",
                requested_by=str(admin.id),
                current_level=1,
                required_level=1,
                status=status,
                created_at=datetime.now(timezone.utc),
            )
        )
        database.session.commit()


@pytest.mark.parametrize("status", ["Pending Approval", "Pending Cancellation"])
def test_la_edicion_responde_409_con_solicitud_vigente(app, entorno_contable, authenticated_client, status):
    """Aprobación o anulación pendiente bloquean GET y POST de edición."""
    del entorno_contable
    quotation_id = _cotizacion(app)
    _solicitud(app, quotation_id, status)
    cliente = authenticated_client("admin")

    assert cliente.get(f"/sales/sales-quotation/{quotation_id}/edit").status_code == 409
    respuesta = cliente.post(
        f"/sales/sales-quotation/{quotation_id}/edit",
        data={"remarks": "Editada con solicitud pendiente"},
    )
    assert respuesta.status_code == 409

    with app.app_context():
        assert database.session.get(SalesQuotation, quotation_id).remarks == "Original"


def test_la_edicion_sigue_disponible_sin_solicitudes(app, entorno_contable, authenticated_client):
    """Sin solicitud vigente el formulario de edición se renderiza."""
    del entorno_contable
    quotation_id = _cotizacion(app)

    respuesta = authenticated_client("admin").get(f"/sales/sales-quotation/{quotation_id}/edit")

    assert respuesta.status_code == 200
