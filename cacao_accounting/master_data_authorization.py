# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Autorización independiente del transporte para operaciones de maestros."""

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.i18n import _
from cacao_accounting.internal_control_service import current_audit_actor


def require_master_action(module: str, action: str) -> None:
    """Exige una identidad activa y permiso de acción en el módulo habilitado."""
    actor_id, _actor_name = current_audit_actor()
    if not actor_id:
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre(module), usuario=actor_id)
    if not getattr(permissions, action, False):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))


def require_master_company_action(module: str, action: str, companies: list[str]) -> None:
    """Exige además acceso a cada compañía afectada por la operación."""
    require_master_action(module, action)
    actor_id, _actor_name = current_audit_actor()
    permissions = Permisos(modulo=obtener_id_modulo_por_nombre(module), usuario=actor_id)
    if any(not permissions.tiene_acceso_compania(company) for company in companies):
        raise PermissionError(_("No se encuentra autorizado para ejecutar esta acción."))
