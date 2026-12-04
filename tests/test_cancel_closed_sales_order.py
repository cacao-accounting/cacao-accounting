# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1820: cancelar orden cerrada no altera reservas de otras órdenes."""

from cacao_accounting.database import SalesOrder, database


def test_cancelar_orden_cerrada_por_http_se_rechaza_sin_cambiarla(app, authenticated_client):
    """La operación de negocio rechaza la orden cerrada y conserva su estado."""
    with app.app_context():
        order = SalesOrder(company="cacao", docstatus=1, status="closed", document_no="SO-1820", customer_name="Cliente 1820")
        database.session.add(order)
        database.session.commit()
        order_id = order.id
    response = authenticated_client("admin").post(f"/sales/sales-order/{order_id}/cancel")

    assert response.status_code == 400
    with app.app_context():
        persisted = database.session.get(SalesOrder, order_id)
        assert persisted is not None
        assert (persisted.docstatus, persisted.status) == (1, "closed")
