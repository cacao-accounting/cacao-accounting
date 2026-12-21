# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#2712: el formulario de nueva orden de compra exige permiso de compras."""

from __future__ import annotations

from cacao_accounting.database import User, database

RUTA = "/buying/purchase-order/new"


def _authenticated_client(app, user_id: str):
    """Autentica un cliente de prueba como el usuario indicado."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_usuario_sin_acceso_a_compras_no_consulta_el_formulario(entorno_contable_aislado):
    """La URL directa devuelve 403 antes de construir el formulario."""
    app = entorno_contable_aislado.app
    with app.app_context():
        user_id = "junior-2712"
        database.session.add(
            User(id=user_id, user=user_id, name="Junior sin compras", password=b"unused", active=True, company="cacao")
        )
        database.session.commit()

    response = _authenticated_client(app, user_id).get(RUTA)

    assert response.status_code == 403
    assert "Nueva Orden de Compra" not in response.get_data(as_text=True)
