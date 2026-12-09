# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""#2594: rutas y servicios de Bancos resuelven el mismo alcance de compañías.

``routes._cash_accessible_companies`` entrega el alcance para filtrar consultas
y ``services._cash_authorized_companies`` el usado por los servicios. Ambos
consumidores deben coincidir tanto en Desktop como en Cloud para no abrir o
cerrar compañías de forma inconsistente entre la UI y el backend.
"""

from __future__ import annotations

from flask import current_app
from flask_login import login_user
from sqlalchemy import inspect, select

from cacao_accounting.bancos.routes import _cash_accessible_companies
from cacao_accounting.bancos.services import _cash_authorized_companies
from cacao_accounting.database import (
    Entity,
    Modules,
    Roles,
    RolesAccess,
    RolesUser,
    User,
    UserCompanyAccess,
    database,
)

COMPANY = "cacao"


def _asegurar_modulo_caja() -> Modules:
    """Garantiza el módulo de caja activo para construir permisos reales."""
    modulo = database.session.execute(select(Modules).filter_by(module="cash")).scalar_one_or_none()
    if modulo is None:
        modulo = Modules(module="cash", default=False, enabled=True)
        database.session.add(modulo)
        database.session.flush()
    return modulo


def _asignar_rol_admin(usuario: User) -> None:
    """Asigna el rol administrativo preexistente o lo crea."""
    rol = database.session.execute(select(Roles).filter_by(name="admin")).scalar_one_or_none()
    if rol is None:
        rol = Roles(name="admin", note="Administrador")
        database.session.add(rol)
        database.session.flush()
    if database.session.execute(select(RolesUser).filter_by(user_id=usuario.id, role_id=rol.id)).scalar_one_or_none() is None:
        database.session.add(RolesUser(user_id=usuario.id, role_id=rol.id, active=True))
    database.session.commit()


def _crear_usuario_consulta(sufijo: str, *, con_permiso: bool) -> User:
    """Crea un usuario con acceso a la compañía y, opcionalmente, consulta de caja."""
    usuario = User(
        id=f"user-{sufijo}",
        user=f"user-{sufijo}",
        name=f"Usuario {sufijo}",
        password=b"x",
        active=True,
    )
    database.session.add(usuario)
    database.session.flush()
    database.session.add(UserCompanyAccess(user_id=usuario.id, company_code=COMPANY))
    if con_permiso:
        modulo = _asegurar_modulo_caja()
        rol = Roles(name=f"caja-{sufijo}", note="Consulta de caja")
        database.session.add(rol)
        database.session.flush()
        database.session.add(RolesAccess(rol_id=rol.id, module_id=modulo.id, access=True, view=True))
        database.session.add(RolesUser(user_id=usuario.id, role_id=rol.id, active=True))
    database.session.commit()
    return usuario


def _alcances(usuario: User, *, desktop: bool) -> tuple[set[str] | None, set[str]]:
    """Materializa el alcance de rutas (None = sin filtro) y el de servicios."""
    app = current_app._get_current_object()
    original = app.config.get("MODO_ESCRITORIO")
    app.config["MODO_ESCRITORIO"] = desktop
    try:
        with app.test_request_context("/"):
            login_user(usuario)
            consulta_rutas = _cash_accessible_companies()
            rutas = None if consulta_rutas is None else {fila[0] for fila in database.session.execute(consulta_rutas).all()}
            servicios = set(_cash_authorized_companies())
    finally:
        app.config["MODO_ESCRITORIO"] = original
    return rutas, servicios


def _assert_mismo_alcance(usuario: User, *, desktop: bool, esperado: set[str]) -> set[str] | None:
    """Compara ambos consumidores y devuelve el alcance crudo de rutas."""
    rutas, servicios = _alcances(usuario, desktop=desktop)
    efectivo = rutas
    if efectivo is None:
        # Desktop admin: sin filtro. El despliegue desktop opera una compañía.
        efectivo = set(database.session.execute(select(Entity.code).where(Entity.enabled.is_(True))).scalars())
    assert efectivo == servicios == esperado
    return rutas


def test_admin_resuelve_el_mismo_alcance_en_desktop_y_cloud(entorno_contable_aislado):
    """El administrador ve la misma compañía en ambos modos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        admin_id = str(inspect(entorno_contable_aislado.admin_user).identity[0])
        admin = database.session.get(User, admin_id)
        assert admin is not None
        _asignar_rol_admin(admin)
        # Desktop conserva el bypass administrativo documentado; Cloud filtra
        # por las compañías autorizadas. En ambos casos el conjunto efectivo
        # coincide con el de los servicios.
        assert _assert_mismo_alcance(admin, desktop=True, esperado={COMPANY}) is None
        assert _assert_mismo_alcance(admin, desktop=False, esperado={COMPANY}) == {COMPANY}


def test_usuario_con_consulta_resuelve_el_mismo_alcance_en_desktop_y_cloud(entorno_contable_aislado):
    """Un usuario autorizado solo en su compañía coincide en ambos modos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        usuario = _crear_usuario_consulta("consulta", con_permiso=True)
        for desktop in (True, False):
            assert _assert_mismo_alcance(usuario, desktop=desktop, esperado={COMPANY}) == {COMPANY}


def test_usuario_sin_consulta_no_recibe_companias_en_ningun_consumidor(entorno_contable_aislado):
    """Sin permiso de consulta ambos consumidores quedan vacíos."""
    app = entorno_contable_aislado.app
    with app.app_context():
        usuario = _crear_usuario_consulta("sin-permiso", con_permiso=False)
        for desktop in (True, False):
            assert _assert_mismo_alcance(usuario, desktop=desktop, esperado=set()) == set()
