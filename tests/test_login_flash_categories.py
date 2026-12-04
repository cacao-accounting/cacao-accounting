# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1908: un fallo de acceso no se presenta con estilo de éxito."""

from __future__ import annotations

from uuid import uuid4

from cacao_accounting.database import User, database


def test_login_fallido_muestra_alerta_de_error(app):
    """Credenciales inválidas usan alert-danger, no alert-success."""
    user_id = f"login-fail-{uuid4().hex[:8]}"
    with app.app_context():
        database.session.add(User(id=user_id, user=user_id, name="Fallo", password=b"x", active=False))
        database.session.commit()

    client = app.test_client()
    try:
        respuesta = client.post("/login", data={"usuario": user_id, "acceso": "mala"}, follow_redirects=True)
        html = respuesta.get_data(as_text=True)

        assert respuesta.status_code == 200
        assert 'class="alert alert-danger' in html
        assert "Inicio de Sesion Incorrecto." in html
        assert "alert-success" not in html
        with client.session_transaction() as session:
            assert "_user_id" not in session
    finally:
        with app.app_context():
            usuario = database.session.get(User, user_id)
            if usuario is not None:
                database.session.delete(usuario)
                database.session.commit()
