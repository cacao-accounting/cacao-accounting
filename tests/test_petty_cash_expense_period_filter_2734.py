# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2734: el listado de gastos de caja chica expone el filtro de período."""

from __future__ import annotations

from sqlalchemy import select

from cacao_accounting.database import User, database


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_listado_de_gastos_renderiza_selector_de_periodo(entorno_contable_aislado):
    """El selector que el backend ya soporta aparece y conserva el período elegido."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(database.session.execute(select(User.id).filter_by(user="admin")).scalar_one())

    response = _authenticated_client(app, admin_id).get(
        "/cash_management/petty-cash-expense/list",
        query_string={
            "company": "cacao",
            "accounting_period_from": "P2026-05",
            "accounting_period_to": "P2026-05",
        },
    )

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'name="accounting_period_from"' in html
    assert 'name="accounting_period_to"' in html
    assert "P2026-05" in html
