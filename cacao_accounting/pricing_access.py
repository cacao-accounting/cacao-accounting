# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Reglas de acceso compartidas para la gestión de listas y precios."""

from __future__ import annotations

from typing import TYPE_CHECKING

from flask_login import current_user

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.runtime_mode import is_desktop_mode

if TYPE_CHECKING:
    from cacao_accounting.database import PriceList


def can_access_price_list_company(price_list: PriceList) -> bool:
    """Comprueba que la lista pertenezca al alcance de compañía del usuario.

    La autorización de escritura la exige el endpoint de edición; esta guarda
    solo resuelve el alcance por compañía de una lista concreta.
    """
    if not getattr(current_user, "is_authenticated", False):
        return False
    if not price_list.company:
        return False
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre("sales"), usuario=current_user.id)
    # #1828: la clasificación admin no sustituye la concesión de compañía en
    # Cloud; Desktop conserva su bypass de compañía única.
    if current_user.classification == "admin":
        if is_desktop_mode():
            return True
        return bool(permissions.tiene_acceso_compania(price_list.company))
    # #2011: la pertenencia a la compañía no sustituye un rol de ventas
    # vigente; una asignación revocada no conserva la gestión de precios.
    return bool(permissions.consultar and permissions.tiene_acceso_compania(price_list.company))


def user_can_edit_price_list(price_list: PriceList) -> bool:
    """Indica si el usuario actual puede editar tarifas de una lista."""
    if not getattr(current_user, "is_authenticated", False):
        return False
    from cacao_accounting.ventas.services import is_sales_price_editor

    return is_sales_price_editor(str(current_user.id)) and can_access_price_list_company(price_list)
