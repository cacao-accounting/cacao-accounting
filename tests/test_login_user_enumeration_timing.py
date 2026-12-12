# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""La autenticación no debe revelar por temporización si un usuario existe."""

from __future__ import annotations

from cacao_accounting.auth import helpers


def test_usuario_inexistente_consume_la_verificacion_argon2(app, monkeypatch):
    """Se ejecuta una verificación señuelo cuando el nombre no existe."""
    verificaciones: list[str] = []
    monkeypatch.setattr(helpers, "_verify_dummy_password", verificaciones.append)

    assert helpers.autenticar_usuario("usuario-que-no-existe", "ClaveCualquiera1!") is None
    assert verificaciones == ["ClaveCualquiera1!"]


def test_usuario_inactivo_no_inicia_sesion(app, reference_users):
    """Un usuario deshabilitado se rechaza aun con su clave correcta."""
    from cacao_accounting.database import User, database

    usuario = reference_users["reader"]
    user_id = usuario.id
    with app.app_context():
        registro = database.session.get(User, user_id)
        assert registro is not None
        registro.active = False
        database.session.commit()

    assert helpers.autenticar_usuario("reader", "ReaderPass!123") is None
