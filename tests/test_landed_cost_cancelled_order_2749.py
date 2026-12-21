# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2749: una OC anulada no abre un costo de importación con 500."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from cacao_accounting.database import PurchaseOrder, User, database

FECHA = date(2026, 5, 15)


def test_orden_anulada_devuelve_rechazo_controlado(entorno_contable_aislado):
    """La URL directa responde 400 y no un error interno."""
    app = entorno_contable_aislado.app
    order = PurchaseOrder(company="cacao", posting_date=FECHA, docstatus=2, transaction_currency="NIO")
    database.session.add(order)
    database.session.commit()
    admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True

    response = client.get(f"/buying/import-landed-cost/new?from_order={order.id}")

    assert response.status_code == 400
