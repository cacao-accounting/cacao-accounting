# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""#1767: dos desactivaciones concurrentes no dejan el sistema sin admin."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from flask import request
from flask_login import current_user

from cacao_accounting import create_app
from cacao_accounting.admin.services import LAST_ADMIN_REQUIRED_MESSAGE
from cacao_accounting.config import configuracion
from cacao_accounting.database import Modules, User, database

pytestmark = pytest.mark.database


@pytest.fixture
def admin_app(tmp_path, isolated_admin_registry):
    """App Cloud aislada con dos usuarios administradores activos."""
    uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if uri.startswith("sqlite"):
        uri = f"sqlite:///{tmp_path / 'last-admin.sqlite'}"
    elif os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    app = create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": uri,
            "SQLALCHEMY_ENGINE_OPTIONS": {
                **configuracion.get("SQLALCHEMY_ENGINE_OPTIONS", {}),
                "pool_size": 4,
                "max_overflow": 0,
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "MODO_ESCRITORIO": False,
        }
    )
    sufijo = uuid4().hex[:6]
    with isolated_admin_registry(app):
        with app.app_context():
            database.create_all()
            admin_module = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
            if admin_module is None:
                database.session.add(Modules(module="admin", default=False, enabled=True))
            else:
                admin_module.enabled = True
            database.session.add_all(
                [
                    User(
                        id=f"adm-a-{sufijo}",
                        user=f"adm-a-{sufijo}",
                        name="A",
                        password=b"x",
                        active=True,
                        classification="admin",
                    ),
                    User(
                        id=f"adm-b-{sufijo}",
                        user=f"adm-b-{sufijo}",
                        name="B",
                        password=b"x",
                        active=True,
                        classification="admin",
                    ),
                ]
            )
            database.session.commit()
            ids = [f"adm-a-{sufijo}", f"adm-b-{sufijo}"]
        yield app, ids


def _post_toggle(app, user_id: str) -> str:
    """Solicita el cambio de estado mediante el endpoint administrativo real."""
    with app.app_context():
        auth_version = database.session.get(User, user_id).auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    response = client.post(
        "/settings/users",
        data={"user_id": user_id, "action": "toggle"},
        follow_redirects=True,
    )
    content = response.get_data(as_text=True)
    if str(LAST_ADMIN_REQUIRED_MESSAGE) in content:
        return "rechazado"
    if f"Usuario {user_id} deshabilitado correctamente." in content:
        return "desactivado"
    return "resultado inesperado"


def test_dos_desactivaciones_concurrentes_conservan_un_admin(admin_app):
    """Exactamente una de las dos transiciones puede completarse."""
    app, ids = admin_app
    barrera = Barrier(2, timeout=30)

    @app.before_request
    def fijar_snapshot_y_arranque_comun():
        """Asegura que ambas peticiones autenticadas comiencen antes del lock."""
        if request.path == "/settings/users" and request.method == "POST" and request.form.get("action") == "toggle":
            assert current_user.is_authenticated
            database.session.execute(database.select(User.id).limit(1)).all()
            barrera.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=2) as pool:
        resultados = list(pool.map(lambda uid: _post_toggle(app, uid), ids))

    assert sorted(resultados) == ["desactivado", "rechazado"], resultados
    with app.app_context():
        consulta = database.select(User).filter_by(active=True, classification="admin")
        activos = database.session.execute(consulta).scalars().all()
        assert len([u for u in activos if u.id in ids]) == 1
