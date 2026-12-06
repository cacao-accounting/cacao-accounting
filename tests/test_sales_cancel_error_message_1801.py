# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1801: una cancelación fallida no anuncia éxito.

Los handlers de pedido, cotización y orden hacían rollback y mostraban el
error, pero continuaban hasta el mensaje de cancelación exitosa. Tras un fallo
de escritura el documento sigue aprobado y la UI no debe afirmar lo contrario.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from flask import get_flashed_messages
from flask_login import login_user
from sqlalchemy.exc import SQLAlchemyError

from cacao_accounting.approval_engine import ApprovalEngine
from cacao_accounting.database import Party, SalesOrder, SalesQuotation, SalesRequest, User, database
from cacao_accounting.ventas import routes as ventas_routes

FECHA = date(2026, 5, 20)


def _cliente_y_admin(app) -> tuple[str, str]:
    """Devuelve (customer_id, admin_id) de la compañía sembrada."""
    with app.app_context():
        cliente = database.session.execute(database.select(Party).filter_by(code="CLI001")).scalar_one()
        admin = database.session.execute(database.select(User).filter_by(user="admin")).scalar_one()
        return str(cliente.id), str(admin.id)


def _documento(app, modelo) -> str:
    """Crea un documento aprobado sin relaciones activas."""
    with app.app_context():
        sufijo = uuid4().hex[:6].upper()
        cliente_id, _ = _cliente_y_admin(app)
        datos = {
            "company": "cacao",
            "document_no": f"{modelo.__name__.upper()}-{sufijo}",
            "customer_id": cliente_id,
            "customer_name": "Cliente 1801",
            "posting_date": FECHA,
            "docstatus": 1,
            "transaction_currency": "NIO",
            "base_currency": "NIO",
            "exchange_rate": Decimal("1"),
        }
        if modelo is SalesOrder:
            datos["status"] = "open"
        registro = modelo(**datos)
        database.session.add(registro)
        database.session.commit()
        return registro.id


@pytest.mark.parametrize(
    ("modelo", "url", "handler", "mensaje_exito"),
    [
        (SalesRequest, "/sales/sales-request/{}/cancel", "ventas_pedido_venta_cancel", "Pedido de venta cancelado."),
        (SalesQuotation, "/sales/sales-quotation/{}/cancel", "ventas_cotizacion_cancel", "Cotización de venta cancelada."),
        (
            SalesOrder,
            "/sales/sales-order/{}/cancel",
            "ventas_orden_venta_cancel",
            "Orden de venta cancelada y reserva liberada.",
        ),
    ],
)
def test_el_fallo_de_cancelacion_no_anuncia_exito(app, entorno_contable, monkeypatch, *, modelo, url, handler, mensaje_exito):
    """Ante SQLAlchemyError solo se muestra el fallo y el documento sigue aprobado."""
    del entorno_contable
    _, admin_id = _cliente_y_admin(app)
    documento_id = _documento(app, modelo)

    def cancelar_falla(_registro):
        raise SQLAlchemyError("fallo de escritura simulado")

    monkeypatch.setattr(ventas_routes, "log_cancel", cancelar_falla)
    monkeypatch.setattr(ApprovalEngine, "is_enabled", staticmethod(lambda _company: False))

    with app.test_request_context(url.format(documento_id), method="POST"):
        admin = database.session.get(User, admin_id)
        login_user(admin)
        respuesta = getattr(ventas_routes, handler)(documento_id)
        mensajes = [mensaje for _categoria, mensaje in get_flashed_messages(with_categories=True)]

    assert respuesta.status_code == 302
    assert mensaje_exito not in mensajes
    assert mensajes, "el fallo debe comunicarse"
    with app.app_context():
        assert database.session.get(modelo, documento_id).docstatus == 1
