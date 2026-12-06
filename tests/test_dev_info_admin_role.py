# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#1641: `/info` rechaza usuarios que no tienen acceso administrativo.

La página de desarrollo revela detalles del sistema y no debe estar disponible
para un usuario autenticado sin clasificación ni asignación administrativa.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import User, database


@pytest.fixture
def dev_info_scenario():
    """Create one authenticated user without administrative access."""
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
        }
    )
    user_id = f"plain-{uuid4().hex[:6]}"

    with app.app_context():
        database.create_all()
        database.session.add(
            User(
                id=user_id,
                user=user_id,
                name="Usuario sin rol administrativo",
                password=b"unused",
                active=True,
                classification="system",
            )
        )
        database.session.commit()

    yield app, user_id

    with app.app_context():
        database.session.remove()
        database.engine.dispose()


def _authenticated_client(app, user_id: str):
    """Authenticate an isolated test client as the requested seeded user."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


def test_user_without_admin_credentials_is_denied(dev_info_scenario):
    """An authenticated system user without an admin role is denied."""
    app, user_id = dev_info_scenario
    client = _authenticated_client(app, user_id)

    assert client.get("/info").status_code == 403
