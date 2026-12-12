# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Cambiar la propia contraseña revoca las demás sesiones del usuario."""

from __future__ import annotations

CURRENT_PASSWORD = "WriterPass!123"
NEW_PASSWORD = "Nueva-Clave-Segura-2026!"


def _change_password(client):
    return client.post(
        "/auth/profile",
        data={
            "current_password": CURRENT_PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
            "cambiar_clave": "Cambiar contraseña",
        },
    )


def test_cambio_de_clave_conserva_la_sesion_actual_y_revoca_las_demas(app, authenticated_client):
    """La sesión que cambia la clave sigue válida; otra sesión del mismo usuario no."""
    actual = authenticated_client("writer")
    otra_sesion = authenticated_client("writer")

    assert otra_sesion.get("/auth/profile").status_code == 200
    response = _change_password(actual)
    assert response.status_code == 302

    assert actual.get("/auth/profile").status_code == 200
    # Un contexto de aplicación nuevo evita reutilizar el usuario cacheado en
    # ``g`` por la petición anterior (artefacto del cliente de pruebas).
    with app.app_context():
        assert otra_sesion.get("/auth/profile").status_code == 302
