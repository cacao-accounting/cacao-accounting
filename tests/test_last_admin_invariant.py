"""#1767/#2231: el sistema no debe quedar sin administradores activos."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from flask import request as flask_request
from flask_login import current_user
from sqlalchemy.exc import OperationalError

from cacao_accounting import create_app
from cacao_accounting.admin import services
from cacao_accounting.config import configuracion
from cacao_accounting.database import Modules, Roles, RolesUser, User, database

WORKERS = 2

pytestmark = pytest.mark.database

LAST_ADMIN_MESSAGE = "El sistema debe conservar al menos un administrador activo."


def _database_uri(tmp_path) -> str:
    """Usa SQLite temporal o el motor externo dedicado de CI."""
    uri = str(configuracion["SQLALCHEMY_DATABASE_URI"])
    if uri.startswith("sqlite"):
        return f"sqlite:///{tmp_path / 'last-admin.sqlite'}"
    if os.environ.get("CHECK_DATABASE", "").strip().lower() not in {"1", "true", "yes", "on"}:
        pytest.skip("Los motores externos requieren CHECK_DATABASE=true y una base dedicada.")
    return uri


def _engine_options() -> dict[str, object]:
    """Ajusta el pool para concurrencia real o el timeout de SQLite."""
    if str(configuracion["SQLALCHEMY_DATABASE_URI"]).startswith("sqlite"):
        return {"connect_args": {"timeout": 30}}
    return {"pool_size": 4, "max_overflow": 0}


def _crear_app(tmp_path):
    return create_app(
        {
            **configuracion,
            "SQLALCHEMY_DATABASE_URI": _database_uri(tmp_path),
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "TESTING": True,
            "MODO_ESCRITORIO": False,
            "SQLALCHEMY_ENGINE_OPTIONS": _engine_options(),
        }
    )


@pytest.fixture
def last_admin_app(tmp_path, isolated_admin_registry):
    """Dos administradores por clasificación en la base dedicada de la prueba."""
    app = _crear_app(tmp_path)
    suffix = uuid4().hex[:6]
    ids = {}
    with isolated_admin_registry(app):
        with app.app_context():
            database.create_all()
            if database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none() is None:
                database.session.add(Modules(module="admin", default=False, enabled=True))
            admin_role = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one_or_none()
            if admin_role is None:
                admin_role = Roles(name="admin", note="admin")
                database.session.add(admin_role)
                database.session.flush()
            for label in ("a", "b"):
                user_id = f"admin-{label}-{suffix}"
                user = User(
                    id=user_id,
                    user=user_id,
                    name=f"Admin {label}",
                    password=b"unused",
                    active=True,
                    classification="admin",
                )
                database.session.add(user)
                database.session.flush()
                database.session.add(RolesUser(user_id=user_id, role_id=admin_role.id, active=True))
                ids[label] = user_id
            ids["admin_role"] = admin_role.id
            database.session.commit()

        yield app, ids

        with app.app_context():
            database.session.execute(database.delete(RolesUser).where(RolesUser.user_id.in_([ids["a"], ids["b"]])))
            database.session.execute(database.delete(User).where(User.id.in_([ids["a"], ids["b"]])))
            database.session.commit()
            database.session.remove()
            database.engine.dispose()


@pytest.fixture
def single_admin_app(tmp_path, request, isolated_admin_registry):
    """Escenario con un único administrador y sin otros privilegiados."""
    parametros = getattr(request, "param", {})
    classification = parametros.get("classification", "admin")
    with_role = parametros.get("with_role", False)
    app = _crear_app(tmp_path)
    suffix = uuid4().hex[:8]
    user_id = f"sole-{suffix}"
    username = f"sole-{suffix}"
    with isolated_admin_registry(app):
        with app.app_context():
            database.create_all()
            modulo_admin = database.session.execute(database.select(Modules).filter_by(module="admin")).scalar_one_or_none()
            if modulo_admin is None:
                database.session.add(Modules(module="admin", default=False, enabled=True))
            else:
                modulo_admin.enabled = True
            database.session.add(
                User(
                    id=user_id,
                    user=username,
                    name="Administrador único",
                    password=b"unused",
                    active=True,
                    classification=classification,
                )
            )
            if with_role:
                admin_role = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one_or_none()
                if admin_role is None:
                    admin_role = Roles(name="admin", note="admin")
                    database.session.add(admin_role)
                    database.session.flush()
                database.session.add(RolesUser(user_id=user_id, role_id=admin_role.id, active=True))
            database.session.commit()
        yield app, user_id, username


def _authenticated(app, user_id: str):
    """Cliente HTTP autenticado como el usuario indicado."""
    with app.app_context():
        auth_version = database.session.get(User, user_id).auth_version
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_auth_version"] = auth_version
        session["_fresh"] = True
    return client


def _active_admin_total(app) -> int:
    from sqlalchemy import func, or_, select

    with app.app_context():
        admin_role = database.session.execute(select(Roles.id).where(Roles.name == "admin")).scalars().first()
        conds = [User.classification == "admin"]
        if admin_role:
            conds.append(
                User.id.in_(select(RolesUser.user_id).where(RolesUser.role_id == admin_role, RolesUser.active.is_(True)))
            )
        return int(
            database.session.execute(select(func.count(User.id)).where(User.active.is_(True), or_(*conds))).scalar() or 0
        )


def _synchronize_admin_posts(app, barrier: Barrier, paths: set[str]) -> None:
    """Inicia conjuntamente POST autenticados antes de evaluar la transición."""

    @app.before_request
    def synchronize_admin_posts():
        if flask_request.method == "POST" and flask_request.path in paths:
            assert current_user.is_authenticated
            database.session.execute(database.select(User.id).limit(1)).all()
            barrier.wait(timeout=10)


def _post_admin_change(app, user_id: str, path: str, data: dict[str, str], success_message: str) -> str:
    """Ejecuta un cambio administrativo y clasifica sus respuestas funcionales."""
    client = _authenticated(app, user_id)
    response = client.post(path, data=data)
    assert response.status_code in {200, 302}
    content = response.get_data(as_text=True)
    if response.status_code == 302:
        with client.session_transaction() as session:
            content += " " + " ".join(message for _, message in session.get("_flashes", []))
    if LAST_ADMIN_MESSAGE in content:
        return "rejected"
    if success_message in content:
        return "ok"
    return f"unexpected response: {content[-1200:]}"


def test_concurrent_http_demotions_cannot_remove_all_admins(last_admin_app):
    """Las rutas reales serializan dos degradaciones concurrentes."""
    app, ids = last_admin_app
    barrier = Barrier(WORKERS, timeout=30)
    paths = {f"/settings/users/{ids[key]}/edit" for key in ("a", "b")}
    _synchronize_admin_posts(app, barrier, paths)

    def demote(user_key: str) -> str:
        user_id = ids[user_key]
        with app.app_context():
            username = database.session.get(User, user_id).user
            database.session.execute(
                database.update(RolesUser)
                .where(RolesUser.user_id == user_id, RolesUser.role_id == ids["admin_role"])
                .values(active=False)
            )
            database.session.commit()
        return _post_admin_change(
            app,
            user_id,
            f"/settings/users/{user_id}/edit",
            {
                "usuario": username,
                "classification": "system",
                "active": "y",
                "guardar_usuario": "Actualizar Usuario",
            },
            "Usuario actualizado correctamente.",
        )

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(demote, ["a", "b"]))

    assert sorted(results) == ["ok", "rejected"]
    assert _active_admin_total(app) == 1
    with app.app_context():
        survivors = (
            database.session.execute(database.select(User.id).where(User.active.is_(True), User.classification == "admin"))
            .scalars()
            .all()
        )
    assert len([user_id for user_id in survivors if user_id in ids.values()]) == 1


@pytest.mark.parametrize("single_admin_app", [{}], indirect=True)
def test_toggle_http_rechaza_desactivar_al_ultimo_admin(single_admin_app):
    """POST real al listado: el último administrador no puede desactivarse."""
    app, user_id, _ = single_admin_app
    client = _authenticated(app, user_id)

    response = client.post(
        "/settings/users",
        data={"user_id": user_id, "action": "toggle"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert LAST_ADMIN_MESSAGE in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(User, user_id).active is True


@pytest.mark.parametrize("single_admin_app", [{}], indirect=True)
def test_edicion_http_rechaza_desclasificar_al_ultimo_admin(single_admin_app):
    """POST real a la edición: el último administrador conserva su clasificación."""
    app, user_id, username = single_admin_app
    client = _authenticated(app, user_id)

    response = client.post(
        f"/settings/users/{user_id}/edit",
        data={"usuario": username, "classification": "system", "active": "y"},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert LAST_ADMIN_MESSAGE in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(User, user_id).classification == "admin"


@pytest.mark.parametrize("single_admin_app", [{"classification": "system", "with_role": True}], indirect=True)
def test_roles_http_rechaza_retirar_el_rol_admin_al_ultimo_admin(single_admin_app):
    """POST real a roles: un administrador por rol no puede quedarse sin él."""
    app, user_id, _ = single_admin_app
    client = _authenticated(app, user_id)

    response = client.post(f"/settings/users/{user_id}/roles", data={}, follow_redirects=True)

    assert response.status_code == 200
    assert LAST_ADMIN_MESSAGE in response.get_data(as_text=True)
    with app.app_context():
        admin_role = database.session.execute(database.select(Roles).filter_by(name="admin")).scalar_one()
        assignment = database.session.execute(
            database.select(RolesUser).filter_by(user_id=user_id, role_id=admin_role.id)
        ).scalar_one()
        assert assignment.active is True


def test_lock_deadlock_se_trata_como_rechazo(last_admin_app, monkeypatch):
    """Un deadlock al bloquear rechaza el POST sin alterar al usuario."""
    app, ids = last_admin_app

    def deadlock(*_args, **_kwargs):
        raise OperationalError("SELECT FOR UPDATE", {}, Exception("deadlock detected"))

    monkeypatch.setattr(services, "_lock_last_admin_users", deadlock)

    response = _authenticated(app, ids["a"]).post(
        "/settings/users",
        data={"user_id": ids["a"], "action": "toggle"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert LAST_ADMIN_MESSAGE in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(User, ids["a"]).active is True
    assert _active_admin_total(app) == 2


def test_commit_deadlock_se_trata_como_rechazo(last_admin_app, monkeypatch):
    """Un deadlock al confirmar revierte el cambio y responde funcionalmente."""
    app, ids = last_admin_app

    def deadlock(*_args, **_kwargs):
        raise OperationalError("COMMIT", {}, Exception("deadlock detected"))

    monkeypatch.setattr(database.session, "commit", deadlock)

    response = _authenticated(app, ids["a"]).post(
        "/settings/users",
        data={"user_id": ids["a"], "action": "toggle"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert LAST_ADMIN_MESSAGE in response.get_data(as_text=True)
    with app.app_context():
        assert database.session.get(User, ids["a"]).active is True
    assert _active_admin_total(app) == 2


def test_concurrent_role_removals_keep_one_role_admin(last_admin_app):
    """Dos POST reales de retirada de rol no dejan sin administrador."""
    app, ids = last_admin_app
    with app.app_context():
        for key in ("a", "b"):
            database.session.get(User, ids[key]).classification = "system"
        database.session.commit()
    barrier = Barrier(WORKERS, timeout=30)
    paths = {f"/settings/users/{ids[key]}/roles" for key in ("a", "b")}
    _synchronize_admin_posts(app, barrier, paths)

    def remove_role(user_key: str) -> str:
        user_id = ids[user_key]
        return _post_admin_change(
            app,
            user_id,
            f"/settings/users/{user_id}/roles",
            {},
            "Roles actualizados correctamente.",
        )

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(remove_role, ["a", "b"]))
    assert sorted(results) == ["ok", "rejected"], results
    assert _active_admin_total(app) == 1
    with app.app_context():
        active_roles = (
            database.session.execute(
                database.select(RolesUser).where(
                    RolesUser.role_id == ids["admin_role"],
                    RolesUser.active.is_(True),
                    RolesUser.user_id.in_([ids["a"], ids["b"]]),
                )
            )
            .scalars()
            .all()
        )
        assert len(active_roles) == 1
