# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2723: la gestión de tasas de cambio es accesible desde la UI contable."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from cacao_accounting.database import ExchangeRate, User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_tasas_de_cambio_tienen_ruta_visible_y_gestion(entorno_contable_aislado):
    """La configuración enlaza el listado y se puede consultar, crear y ver."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())
        rate = ExchangeRate(origin="USD", destination="NIO", rate=Decimal("36.5"), date=date(2026, 5, 15))
        database.session.add(rate)
        database.session.commit()
        rate_id = str(rate.id)

    client = _authenticated_client(app, admin_id)
    workspace = client.get("/accounting", follow_redirects=True)
    listing = client.get("/accounting/exchange")
    detail = client.get(f"/accounting/exchange/{rate_id}")
    create_form = client.get("/accounting/exchange/new")

    assert workspace.status_code == 200
    assert "/accounting/exchange" in workspace.get_data(as_text=True)
    assert listing.status_code == 200
    listing_body = listing.get_data(as_text=True)
    assert "USD" in listing_body and "NIO" in listing_body
    assert detail.status_code == 200
    assert create_form.status_code == 200
