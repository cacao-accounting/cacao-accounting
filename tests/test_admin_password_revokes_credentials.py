# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""P4/#1355: el cambio administrativo de clave revoca credenciales.

Cambiar la contraseña desde administración debe invalidar sesiones y tokens
del usuario afectado, igual que el restablecimiento por correo.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from flask import g

from cacao_accounting.auth import proteger_passwd, validar_acceso
from cacao_accounting.database import Modules, User, database


@pytest.fixture(name="admin_module_enabled")
def enable_admin_module(app):
    """Enable the admin module during the route test and restore its prior state."""
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        created = module is None
        previous = None if created else module.enabled
        if created:
            database.session.add(Modules(module="admin", default=False, enabled=True))
        else:
            module.enabled = True
        database.session.commit()
    yield
    with app.app_context():
        module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
        if module is not None:
            if created:
                database.session.delete(module)
            else:
                module.enabled = previous
            database.session.commit()


def test_admin_password_change_revokes_existing_credentials(app, authenticated_client, admin_module_enabled):
    """The administrative password form invalidates sessions and API tokens."""
    del admin_module_enabled
    suffix = uuid4().hex[:6]
    user_id = f"target-{suffix}"
    with app.app_context():
        user = User(
            id=user_id,
            user=user_id,
            name="Usuario objetivo",
            password=proteger_passwd("ClaveAnterior-2026!"),
            active=True,
            token="jwt-previo",
            auth_version=0,
        )
        database.session.add(user)
        database.session.commit()
        session_auth_version = user.auth_version

    session_client = app.test_client()
    with session_client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = session_auth_version
        session["_fresh"] = True

    try:
        with app.app_context():
            assert validar_acceso(user_id, "ClaveAnterior-2026!")

        assert session_client.get("/app").status_code == 200
        g.pop("_login_user", None)

        response = authenticated_client().post(
            f"/settings/users/{user_id}/password",
            data={"password": "NuevaClave-2026!", "confirm_password": "NuevaClave-2026!"},
        )

        assert response.status_code == 302
        assert response.headers["Location"].endswith("/settings/users")
        with app.app_context():
            user = database.session.get(User, user_id)
            assert user is not None
            assert user.token is None
            assert validar_acceso(user_id, "NuevaClave-2026!")
            assert not validar_acceso(user_id, "ClaveAnterior-2026!")

        g.pop("_login_user", None)
        session_response = session_client.get("/app")
        assert session_response.status_code == 302
        assert session_response.headers["Location"].endswith("/login")
    finally:
        with app.app_context():
            user = database.session.get(User, user_id)
            if user is not None:
                database.session.delete(user)
                database.session.commit()
