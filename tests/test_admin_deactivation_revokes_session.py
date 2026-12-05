# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1732: desactivar un usuario invalida las sesiones Flask ya emitidas."""

from __future__ import annotations

from uuid import uuid4

import pytest
from flask import g

from cacao_accounting.database import Modules, User, database


@pytest.fixture(name="admin_module_enabled")
def enable_cloud_admin_modules(app):
    """Activa temporalmente Cloud/admin y restaura la configuración anterior."""
    with app.app_context():
        previous_mode_present = "MODO_ESCRITORIO" in app.config
        previous_mode = app.config.get("MODO_ESCRITORIO")
        app.config["MODO_ESCRITORIO"] = False
        previous_modules = {}
        for module_name in ("admin", "accounting"):
            module = database.session.execute(database.select(Modules).filter_by(module=module_name)).scalar_one_or_none()
            previous_modules[module_name] = None if module is None else module.enabled
            if module is None:
                database.session.add(Modules(module=module_name, default=False, enabled=True))
            else:
                module.enabled = True
        database.session.commit()
    yield
    with app.app_context():
        for module_name, previous_enabled in previous_modules.items():
            module = database.session.execute(database.select(Modules).filter_by(module=module_name)).scalar_one_or_none()
            if module is not None:
                if previous_enabled is None:
                    database.session.delete(module)
                else:
                    module.enabled = previous_enabled
        database.session.commit()
        if previous_mode_present:
            app.config["MODO_ESCRITORIO"] = previous_mode
        else:
            app.config.pop("MODO_ESCRITORIO", None)


def test_desactivar_usuario_revoca_su_sesion_existente(app, authenticated_client, admin_module_enabled, entorno_contable):
    """Una sesión activa redirige al login después de desactivar su cuenta."""
    del admin_module_enabled, entorno_contable
    user_id = f"session-revocation-{uuid4().hex[:8]}"
    with app.app_context():
        database.session.add(
            User(
                id=user_id,
                user=user_id,
                name="Usuario de sesión",
                password=b"unused",
                active=True,
                classification="user",
                auth_version=0,
            )
        )
        database.session.commit()

    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = 0
        session["_fresh"] = True

    try:
        assert client.get("/app").status_code == 200
        g.pop("_login_user", None)
        admin_client = authenticated_client("admin")
        assert admin_client.get("/settings").status_code == 200
        assert admin_client.get("/settings/users").status_code == 200
        response = admin_client.post("/settings/users", data={"action": "toggle", "user_id": user_id}, follow_redirects=False)

        assert response.status_code == 302, response.get_data(as_text=True)
        assert response.headers["Location"].endswith("/settings/users")
        with app.app_context():
            user = database.session.get(User, user_id)
            assert user is not None
            assert user.active is False

        g.pop("_login_user", None)
        expired_session_response = client.get("/app")
        assert expired_session_response.status_code == 302
        assert expired_session_response.headers["Location"].endswith("/login")
    finally:
        with app.app_context():
            user = database.session.get(User, user_id)
            if user is not None:
                database.session.delete(user)
            database.session.commit()
