# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Reglas de acceso compartidas para la gestión de listas y precios."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING, Protocol

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.runtime_mode import is_desktop_mode

if TYPE_CHECKING:
    from cacao_accounting.database import PriceList


def _is_admin_user() -> bool:
    """Indica si el usuario autenticado tiene clasificación administrativa."""
    user = _pricing_actor()
    return user is not None and user.classification == "admin"


def _pricing_actor() -> Any:
    """Resuelve el usuario activo desde el contexto confiable de ejecución."""
    from cacao_accounting.database import User, database
    from cacao_accounting.internal_control_service import current_audit_actor

    actor_id, _actor_name = current_audit_actor()
    user = database.session.get(User, actor_id) if actor_id else None
    return user if user is not None and user.active is True else None


def _module_permissions(module_name: str) -> Permisos:
    """Devuelve los permisos del usuario para el módulo indicado."""
    user = _pricing_actor()
    return Permisos(modulo=obtener_id_modulo_por_nombre(module_name), usuario=user.id if user else None)


def _has_company_access(module_name: str, company: str | None) -> bool:
    """Comprueba acceso de consulta y compañía en un módulo."""
    if not company:
        return False
    permissions = _module_permissions(module_name)
    return bool(permissions.consultar and permissions.tiene_acceso_compania(company))


def _list_modules(price_list: PriceList) -> set[str]:
    """Módulos que gobiernan una lista según sus banderas compra/venta."""
    modules: set[str] = set()
    if price_list.is_selling:
        modules.add("sales")
    if price_list.is_buying:
        modules.add("purchases")
    if not modules:
        modules.add("sales")
    return modules


def _admin_company_access(company: str | None) -> bool:
    """En Cloud el admin solo accede a compañías asignadas explícitamente."""
    user = _pricing_actor()
    if not company or user is None:
        return False
    if is_desktop_mode():
        return True
    from cacao_accounting.database import Entity, UserCompanyAccess, database

    return bool(
        database.session.execute(
            database.select(UserCompanyAccess.id)
            .join(Entity, Entity.code == UserCompanyAccess.company_code)
            .where(
                UserCompanyAccess.user_id == user.id,
                UserCompanyAccess.company_code == company,
                Entity.enabled.is_(True),
            )
        ).scalar_one_or_none()
    )


def can_access_price_list_company(price_list: PriceList) -> bool:
    """Comprueba que la lista pertenezca al alcance de compañía del usuario.

    La autorización de escritura la exige el endpoint de edición; esta guarda
    solo resuelve el alcance por compañía de una lista concreta.
    """
    if _pricing_actor() is None:
        return False
    if not price_list.company:
        return False
    modules = _list_modules(price_list)
    if _is_admin_user():
        return _admin_company_access(price_list.company)
    return any(_has_company_access(module, price_list.company) for module in modules)


def is_purchasing_price_editor(user_id: str | None) -> bool:
    """Indica si el usuario posee un rol activo de gestión de precios de compra."""
    if not user_id:
        return False
    from cacao_accounting.database import Roles, RolesUser, User, database

    user = database.session.get(User, user_id)
    if user and user.classification == "admin":
        return True
    role_ids = database.select(Roles.id).where(
        (Roles.name.in_(("purchasing_manager", "Gerente de Compras")))
        | (Roles.note.in_(("Jefe de Compras", "Gerente de Compras")))
    )
    return (
        database.session.execute(
            database.select(RolesUser).where(
                RolesUser.user_id == user_id,
                RolesUser.role_id.in_(role_ids),
                RolesUser.active.is_(True),
            )
        ).scalar_one_or_none()
        is not None
    )


class _PriceListLike(Protocol):
    """Atributos mínimos para validar edición de una lista de precios."""

    company: str | None
    is_selling: bool
    is_buying: bool


def _can_edit_module_prices(price_list: _PriceListLike, module_name: str, editor_check: bool) -> bool:
    """Valida permiso editorial del módulo y acceso a la compañía de la lista."""
    return bool(editor_check and _has_company_access(module_name, price_list.company))


def user_can_edit_price_list(price_list: Any) -> bool:
    """Indica si el usuario actual puede editar tarifas de una lista."""
    user = _pricing_actor()
    if user is None:
        return False
    from cacao_accounting.ventas.services import is_sales_price_editor

    user_id = str(user.id)
    if _is_admin_user():
        return _admin_company_access(price_list.company)
    if price_list.is_selling and price_list.is_buying:
        return _can_edit_module_prices(price_list, "sales", is_sales_price_editor(user_id)) and _can_edit_module_prices(
            price_list, "purchases", is_purchasing_price_editor(user_id)
        )
    if price_list.is_selling:
        return _can_edit_module_prices(price_list, "sales", is_sales_price_editor(user_id))
    if price_list.is_buying:
        return _can_edit_module_prices(price_list, "purchases", is_purchasing_price_editor(user_id))
    return False


def user_can_manage_price_lists() -> bool:
    """Indica si el usuario puede abrir la administración de listas y precios."""
    user = _pricing_actor()
    if user is None:
        return False
    if _is_admin_user():
        return True
    from cacao_accounting.ventas.services import is_sales_price_editor

    user_id = str(user.id)
    return bool(is_sales_price_editor(user_id) or is_purchasing_price_editor(user_id))
